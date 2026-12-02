import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.exc import DBAPIError

from app.core.config.base import get_settings
from app.order.api.requests.order.create import OrderCreateREQT
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
)
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutResultDTO, checkout_request_fingerprint
from app.order.exceptions.order import (
    BooksBusyERR,
    CheckoutIntentConflictERR,
    OrderBookNotAvailableERR,
    OrderItemsLimitExceededERR,
    OrderQuantityInvalidERR,
)
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.pricing import calculate_catalog_line_price, get_catalog_currency, to_minor_units
from app.shared.service.infrastructure.base import is_exists
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.exception.customer.exists import CustomerNotFoundERR

settings = get_settings()

# SQLSTATE 55P03 — lock_not_available:
# строки уже заблокированы другой транзакцией (FOR UPDATE NOWAIT)
_LOCK_NOT_AVAILABLE = "55P03"
_STRIPE_CREATE_RETRY_WINDOW = timedelta(hours=23)


def _is_lock_not_available(exc: DBAPIError) -> bool:
    orig = exc.orig
    code = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    return code == _LOCK_NOT_AVAILABLE or _LOCK_NOT_AVAILABLE in str(orig)


class BuyBooks:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        book_repository: BookSQLAlchemyREPO,
        user_repository: CustomerSQLAlchemyREPO,
        order_repository: OrderSQLAlchemyRepository,
        stripe_checkout: StripeCheckoutGateway,
    ):
        self._transaction = transaction
        self.book_repository = book_repository
        self.user_repository = user_repository
        self.order_repository = order_repository
        self.stripe_checkout = stripe_checkout

    async def buy(
        self,
        user_id: int,
        order_data: OrderCreateREQT | None = None,
        payment_method: PaymentMethodENUM = PaymentMethodENUM.CARD,
        *,
        idempotency_key: str,
        load_order_data: Callable[[], Awaitable[OrderCreateREQT]] | None = None,
    ) -> CheckoutResultDTO:
        fingerprint = checkout_request_fingerprint(order_data, payment_method)
        async with self._transaction:
            await self.order_repository.lock_checkout_intent(user_id, idempotency_key)
            order = await self.order_repository.get_by_checkout_intent(
                user_id, idempotency_key,
            )
            if order is None:
                if order_data is None:
                    if load_order_data is None:
                        raise ValueError("a cart loader is required for cart checkout")
                    order_data = await load_order_data()
                order = await self._reserve(
                    user_id, order_data, payment_method, idempotency_key, fingerprint,
                )
            elif order.request_fingerprint != fingerprint:
                raise CheckoutIntentConflictERR()

            result = self._result(order)
            checkout_request = order.payment.stripe_checkout_request
            can_create = (
                order.status == OrderStatusENUM.PENDING
                and order.payment.status == PaymentStatusENUM.PENDING
                and order.payment.transaction_id is None
                and checkout_request is not None
                and datetime.now(timezone.utc) - order.created_at < _STRIPE_CREATE_RETRY_WINDOW
            )
        if not can_create or checkout_request is None:
            return result

        # Stripe runs outside the stock transaction. Concurrent retries use the
        # same key and the same persisted parameters, including the deadline.
        checkout_session = await self.stripe_checkout.create(result.payment_id, checkout_request)

        async with self._transaction:
            order = await self.order_repository.get_by_id_with_items(
                result.order_id, for_update=True,
            )
            if order is None:
                return result
            payment = order.payment
            if checkout_session is not None and payment.transaction_id is None:
                payment.transaction_id = checkout_session.id
                payment.stripe_checkout_request = None
                if order.status == OrderStatusENUM.PENDING:
                    payment.stripe_checkout_url = checkout_session.url
            return self._result(order)

    async def _reserve(
        self,
        user_id: int,
        order_data: OrderCreateREQT,
        payment_method: PaymentMethodENUM,
        idempotency_key: str,
        fingerprint: str,
    ) -> OrderModel:
        items = order_data.items
        if not 1 <= len(items) <= 10:
            raise OrderItemsLimitExceededERR()

        user = await is_exists(
            self.user_repository.get_by_id(id=user_id),
            CustomerNotFoundERR(),
        )
        try:
            books = await self.book_repository.get_list_by_ids_for_update(
                [item.book_id for item in items],
            )
        except DBAPIError as exc:
            if _is_lock_not_available(exc):
                raise BooksBusyERR() from exc
            raise

        books_map = {book.id: book for book in books}
        currency = get_catalog_currency()
        total_amount = Decimal("0.00")
        order_items: list[OrderItemModel] = []
        line_items: list[dict] = []
        for item in items:
            if item.quantity <= 0:
                raise OrderQuantityInvalidERR()

            book = books_map.get(item.book_id)
            if book is None or not book.is_available or book.quantity < item.quantity:
                raise OrderBookNotAvailableERR(item.book_id)

            price = calculate_catalog_line_price(book.price, book.discount_percent, item.quantity)
            book.quantity -= item.quantity
            total_amount += price.total_amount
            order_items.append(OrderItemModel(
                book_id=book.id,
                quantity=item.quantity,
                price=price.unit_price,
            ))
            line_items.append({
                "price_data": {
                    "currency": currency.lower(),
                    "unit_amount": to_minor_units(price.unit_price),
                    "product_data": {"name": book.title},
                },
                "quantity": item.quantity,
            })

        order = OrderModel(
            user_id=user.id,
            total_amount=total_amount,
            status=OrderStatusENUM.PENDING,
            items=order_items,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
            payment=PaymentModel(
                amount=total_amount,
                currency=currency,
                method=payment_method,
                status=PaymentStatusENUM.PENDING,
            ),
        )
        session = self.order_repository.session
        session.add(order)
        await session.flush()

        stripe_settings = settings.stripe
        # Send a small margin over Stripe's 30-minute minimum for network latency.
        session_minutes = max(31, stripe_settings.checkout_ttl_minutes)
        order.payment.stripe_checkout_request = {
            "mode": "payment",
            "payment_method_types": ["card"],
            "adaptive_pricing": {"enabled": False},
            "customer_email": user.email,
            "expires_at": int(time.time()) + session_minutes * 60,
            "line_items": line_items,
            "success_url": stripe_settings.success_url.format(order_id=order.id),
            "cancel_url": stripe_settings.cancel_url.format(order_id=order.id),
            "metadata": {"order_id": str(order.id), "payment_id": str(order.payment.id)},
        }
        return order

    @staticmethod
    def _result(order: OrderModel) -> CheckoutResultDTO:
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
