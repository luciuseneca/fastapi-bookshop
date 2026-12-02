import logging
from collections import Counter
from datetime import datetime, timezone
from enum import StrEnum

from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.pricing import to_minor_units
from app.user.db.postgres.models import CUSTOMER_EVENT_WEIGHTS, CustomerEventENUM, CustomerEventModel
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh

logger = logging.getLogger(__name__)


class ReconciliationOutcome(StrEnum):
    UNCHANGED = "unchanged"
    PAID = "paid"
    CANCELED = "canceled"
    REFUND_REQUIRED = "refund_required"


class ReconcileOrderCheckout:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        order_repository: OrderSQLAlchemyRepository,
        book_repository: BookSQLAlchemyREPO,
        cart_repository: CartSQLAlchemyRepository,
        event_repository: CustomerEventSQLAlchemyREPO,
        profile_refresh: CustomerRecoProfileRefresh,
    ):
        self._transaction = transaction
        self._order_repository = order_repository
        self._book_repository = book_repository
        self._cart_repository = cart_repository
        self._event_repository = event_repository
        self._profile_refresh = profile_refresh

    async def apply(self, checkout: StripeCheckout) -> ReconciliationOutcome:
        if not (checkout.succeeded or checkout.expired):
            return ReconciliationOutcome.UNCHANGED

        async with self._transaction:
            order = await self._order_repository.get_by_id_with_items(
                checkout.order_id, for_update=True, load_books=checkout.succeeded,
            )
            if order is None or order.payment is None or order.payment.id != checkout.payment_id:
                return ReconciliationOutcome.UNCHANGED

            payment = order.payment
            if (
                payment.transaction_id not in (None, checkout.session_id)
                or checkout.currency is None
                or payment.currency not in (None, checkout.currency)
                or checkout.amount_total != to_minor_units(payment.amount)
            ):
                logger.warning("Stripe checkout does not match local order %d", order.id)
                return ReconciliationOutcome.UNCHANGED

            if payment.status == PaymentStatusENUM.SUCCESS:
                return ReconciliationOutcome.UNCHANGED
            if order.status != OrderStatusENUM.PENDING and not (
                checkout.succeeded and order.status == OrderStatusENUM.CANCELED
            ):
                return ReconciliationOutcome.UNCHANGED

            # A signed notification may arrive before checkout creation saves the session ID.
            payment.transaction_id = checkout.session_id
            payment.currency = checkout.currency
            payment.stripe_checkout_request = None
            payment.stripe_checkout_url = None

            if checkout.expired:
                await self._cancel(order)
                return ReconciliationOutcome.CANCELED

            outcome = await self._confirm(order, checkout)
            user_id = order.user_id

        if outcome == ReconciliationOutcome.PAID:
            await self._profile_refresh.after_events_saved(user_id)
        elif outcome == ReconciliationOutcome.REFUND_REQUIRED:
            logger.warning("Order %d requires a refund after late payment", checkout.order_id)
        return outcome

    async def _lock_books(self, order: OrderModel) -> tuple[Counter[int], dict[int, BookModel]]:
        quantities: Counter[int] = Counter()
        for item in order.items:
            quantities[item.book_id] += item.quantity

        books = await self._book_repository.get_list_by_ids_for_update(sorted(quantities), nowait=False)
        return quantities, {book.id: book for book in books}

    async def _cancel(self, order: OrderModel) -> None:
        quantities, books = await self._lock_books(order)
        for book_id, quantity in quantities.items():
            books[book_id].quantity += quantity

        order.status = OrderStatusENUM.CANCELED
        order.payment.status = PaymentStatusENUM.FAILED

    async def _confirm(self, order: OrderModel, checkout: StripeCheckout) -> ReconciliationOutcome:
        payment = order.payment
        payment.status = PaymentStatusENUM.SUCCESS
        payment.payment_intent_id = checkout.payment_intent_id
        payment.paid_at = checkout.paid_at or datetime.now(timezone.utc)

        if order.status == OrderStatusENUM.CANCELED:
            quantities, books = await self._lock_books(order)
            if len(books) != len(quantities) or any(
                not book.is_available or book.quantity < quantities[book.id] for book in books.values()
            ):
                order.status = OrderStatusENUM.REFUND_REQUIRED
                return ReconciliationOutcome.REFUND_REQUIRED

            for book_id, quantity in quantities.items():
                books[book_id].quantity -= quantity

        order.status = OrderStatusENUM.PAID
        self._event_repository.add_many([
            CustomerEventModel(
                user_id=order.user_id,
                book_id=item.book_id,
                event_type=CustomerEventENUM.PURCHASE,
                metada={"order_item_id": item.id},
                category_id=item.book.category_id,
                author_id=item.book.author_id,
                weight=CUSTOMER_EVENT_WEIGHTS[CustomerEventENUM.PURCHASE],
                created_at=payment.paid_at,
            )
            for item in order.items
        ])
        await self._cart_repository.remove_items_by_customer_and_books(
            user_id=order.user_id,
            book_ids=[item.book_id for item in order.items],
        )
        return ReconciliationOutcome.PAID
