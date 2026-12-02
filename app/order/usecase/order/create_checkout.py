import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import DBAPIError

from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutResultDTO
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway, StripeCheckoutRejected
from app.order.usecase.order.checkout_stock import cancel_checkout_reservation
from app.order.usecase.order.reconcile import checkout_mismatch_reason
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

logger = logging.getLogger(__name__)

STRIPE_CREATE_RETRY_WINDOW = timedelta(hours=23)
CHECKOUT_SAVE_SECONDS = 2.0


def checkout_result(order: OrderModel) -> CheckoutResultDTO:
    payment = order.payment
    return CheckoutResultDTO(
        order_id=order.id,
        payment_id=payment.id,
        stripe_checkout_url=(
            payment.stripe_checkout_url if order.status == OrderStatusENUM.PENDING else None
        ),
        order_status=order.status,
        payment_status=payment.status,
    )


class CreateOrderCheckout:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        order_repository: OrderSQLAlchemyRepository,
        book_repository: BookSQLAlchemyREPO,
        stripe_checkout: StripeCheckoutGateway,
    ):
        self._transaction = transaction
        self._orders = order_repository
        self._books = book_repository
        self._stripe = stripe_checkout

    async def create(self, order_id: int) -> CheckoutResultDTO | None:
        async with self._transaction:
            order = await self._orders.get_by_id_with_items(order_id, for_update=True, load_books=False)
            if order is None or order.payment is None:
                return None

            payment = order.payment
            request = payment.stripe_checkout_request
            if not self._needs_session(order) or request is None:
                return checkout_result(order)

            now = datetime.now(timezone.utc)
            expires_at = request["expires_at"]
            previous_start = payment.stripe_checkout_started_at
            first_dispatch = payment.stripe_checkout_attempt_id is not None and previous_start is None
            can_dispatch = (
                payment.stripe_checkout_rejected_at is None
                and now.timestamp() < expires_at
                and now - order.created_at < STRIPE_CREATE_RETRY_WINDOW
            )
            if can_dispatch:
                # A concurrent dispatch invalidates the first request's authority to release stock.
                dispatch = max(now, previous_start + timedelta(microseconds=1)) if previous_start else now
                payment.stripe_checkout_started_at = dispatch
            pending = checkout_result(order)

        if not can_dispatch:
            return await self._save(pending)

        rejected = False
        try:
            created = await self._stripe.create(pending.payment_id, request)
        except StripeCheckoutRejected:
            created = None
            rejected = first_dispatch

        if created is None and not rejected:
            return pending
        return await self._save(pending, created=created, rejected_dispatch=dispatch if rejected else None)

    async def _save(
        self,
        pending: CheckoutResultDTO,
        *,
        created: StripeCheckout | None = None,
        rejected_dispatch: datetime | None = None,
    ) -> CheckoutResultDTO:
        try:
            async with asyncio.timeout(CHECKOUT_SAVE_SECONDS):
                if created is not None or rejected_dispatch is not None:
                    result = await self._finish(pending, created, rejected_dispatch)
                    if rejected_dispatch is None:
                        return result
                return await self._release_if_unpayable(pending)
        except (DBAPIError, TimeoutError) as exc:
            logger.warning(
                "Stripe checkout result for order %d could not be finalized (%s)",
                pending.order_id, type(exc).__name__,
            )
            return pending

    async def _finish(
        self,
        pending: CheckoutResultDTO,
        created: StripeCheckout | None,
        rejected_dispatch: datetime | None,
    ) -> CheckoutResultDTO:
        async with self._transaction:
            order = await self._orders.get_by_id_with_items(pending.order_id, for_update=True, load_books=False)
            if order is None or order.payment is None:
                return pending
            if not self._needs_session(order):
                return checkout_result(order)

            payment = order.payment
            if created is not None:
                reason = checkout_mismatch_reason(order, created, allow_legacy_discovery=True)
                if reason is None:
                    reason = await self._orders.get_stripe_binding_conflict(
                        payment.id, created.session_id, created.payment_intent_id,
                    )
                if reason is None:
                    expires_at = payment.stripe_checkout_request["expires_at"]
                    payment.transaction_id = created.session_id
                    payment.stripe_checkout_request = None
                    if created.status == "open" and datetime.now(timezone.utc).timestamp() < expires_at:
                        payment.stripe_checkout_url = created.url
                else:
                    logger.warning("Stripe checkout response does not match order %d (%s)", order.id, reason)
            elif rejected_dispatch is not None and payment.stripe_checkout_started_at == rejected_dispatch:
                payment.stripe_checkout_rejected_at = datetime.now(timezone.utc)

            return checkout_result(order)

    async def _release_if_unpayable(self, pending: CheckoutResultDTO) -> CheckoutResultDTO:
        async with self._transaction:
            order = await self._orders.get_by_id_with_items(pending.order_id, for_update=True, load_books=False)
            if order is None or order.payment is None:
                return pending
            payment = order.payment
            request = payment.stripe_checkout_request
            never_sent_and_expired = (
                request is not None
                and payment.stripe_checkout_attempt_id is not None
                and payment.stripe_checkout_started_at is None
                and datetime.now(timezone.utc).timestamp() >= request["expires_at"]
            )
            if self._needs_session(order) and (payment.stripe_checkout_rejected_at or never_sent_and_expired):
                await cancel_checkout_reservation(order, self._books)

            return checkout_result(order)

    @staticmethod
    def _needs_session(order: OrderModel) -> bool:
        return (
            order.status == OrderStatusENUM.PENDING
            and order.payment.status == PaymentStatusENUM.PENDING
            and order.payment.transaction_id is None
        )
