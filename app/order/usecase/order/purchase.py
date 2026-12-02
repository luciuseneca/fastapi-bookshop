import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from time import monotonic
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from app.core.config.base import get_settings
from app.order.api.requests.order.create import OrderCreateREQT
from app.order.db.errors import classify_db_error
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
)
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutItemDTO, CheckoutResultDTO, checkout_request_fingerprint
from app.order.exceptions.order import (
    BooksBusyERR,
    CheckoutIntentConflictERR,
    CheckoutReservationLimitERR,
    OrderAmountOutOfRangeERR,
    OrderBookNotAvailableERR,
    OrderDuplicateBookERR,
    OrderItemsLimitExceededERR,
    OrderQuantityInvalidERR,
    OrderQuantityLimitExceededERR,
)
from app.order.observability import log_order_metric
from app.order.usecase.order.create_checkout import CreateOrderCheckout, checkout_result
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.pricing import calculate_catalog_line_price, get_catalog_currency, to_minor_units
from app.shared.service.infrastructure.base import is_exists
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.exception.customer.exists import CustomerNotFoundERR
from app.user.exception.customer.not_active import CustomerNotActiveERR
from app.user.exception.jwt.forbidden import JwtRoleForbiddenERR

settings = get_settings()
logger = logging.getLogger(__name__)

MAX_ORDER_TOTAL = Decimal("99999999.99")


class BuyBooks:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        book_repository: BookSQLAlchemyREPO,
        user_repository: CustomerSQLAlchemyREPO,
        order_repository: OrderSQLAlchemyRepository,
        create_checkout: CreateOrderCheckout,
    ):
        self._transaction = transaction
        self.book_repository = book_repository
        self.user_repository = user_repository
        self.order_repository = order_repository
        self._create_checkout = create_checkout

    async def buy(
        self,
        user_id: int,
        order_data: OrderCreateREQT | None = None,
        payment_method: PaymentMethodENUM = PaymentMethodENUM.CARD,
        *,
        idempotency_key: str,
        load_cart_items: Callable[[], Awaitable[list[CheckoutItemDTO]]] | None = None,
    ) -> CheckoutResultDTO:
        fingerprint = checkout_request_fingerprint(order_data, payment_method)
        async with self._transaction.root():
            await self.order_repository.lock_checkout_intent(user_id, idempotency_key)
            order = await self.order_repository.get_by_checkout_intent(
                user_id, idempotency_key,
            )
            if order is None:
                user = await is_exists(
                    self.user_repository.get_by_id_for_checkout(user_id),
                    CustomerNotFoundERR(),
                )
                if user.status != UserStatusENUM.ACTIVE:
                    raise CustomerNotActiveERR(code=403)
                if user.role != UserRoleENUM.CUSTOMER:
                    raise JwtRoleForbiddenERR()

                if order_data is None:
                    if load_cart_items is None:
                        raise ValueError("a cart loader is required for cart checkout")
                    items = await load_cart_items()
                else:
                    items = [CheckoutItemDTO(item.book_id, item.quantity) for item in order_data.items]
                order = await self._reserve(
                    user, items, payment_method, idempotency_key, fingerprint,
                )
            elif order.request_fingerprint != fingerprint:
                raise CheckoutIntentConflictERR()

            result = checkout_result(order)
            needs_session = (
                result.order_status == OrderStatusENUM.PENDING
                and order.payment.transaction_id is None
                and order.payment.stripe_checkout_request is not None
            )
        if not needs_session:
            return result
        return await self._create_checkout.create(result.order_id) or result

    async def _reserve(
        self,
        user: UserModel,
        items: list[CheckoutItemDTO],
        payment_method: PaymentMethodENUM,
        idempotency_key: str,
        fingerprint: str,
    ) -> OrderModel:
        if not 1 <= len(items) <= 10:
            raise OrderItemsLimitExceededERR()

        book_ids = [item.book_id for item in items]
        if len(set(book_ids)) != len(book_ids):
            raise OrderDuplicateBookERR()
        if any(item.quantity <= 0 for item in items):
            raise OrderQuantityInvalidERR()

        limits = settings.order
        requested_units = sum(item.quantity for item in items)
        if requested_units > limits.max_active_checkout_units:
            raise OrderQuantityLimitExceededERR(limits.max_active_checkout_units)

        # The buyer row stays locked through the reservation commit.
        active_orders, active_units = await self.order_repository.get_pending_reservation_usage(user.id)
        if (
            active_orders >= limits.max_active_checkout_orders
            or active_units + requested_units > limits.max_active_checkout_units
        ):
            raise CheckoutReservationLimitERR()

        started = monotonic()
        try:
            books = await self.book_repository.get_list_by_ids_for_update(book_ids)
        except DBAPIError as exc:
            _, sqlstate = classify_db_error(exc)
            if sqlstate in {"55P03", "40P01"}:
                log_order_metric(
                    logger, "checkout_stock_lock_conflicts_total", 1,
                    source="purchase", sqlstate=sqlstate,
                )
            if sqlstate == "55P03":
                raise BooksBusyERR() from exc
            raise
        finally:
            log_order_metric(logger, "checkout_stock_lock_duration_seconds", monotonic() - started, source="purchase")

        books_map = {book.id: book for book in books}
        currency = get_catalog_currency()
        total_amount = Decimal("0.00")
        order_items: list[OrderItemModel] = []
        line_items: list[dict] = []
        for item in items:
            book = books_map.get(item.book_id)
            if book is None or not book.is_available or book.quantity < item.quantity:
                raise OrderBookNotAvailableERR(item.book_id)

            price = calculate_catalog_line_price(book.price, book.discount_percent, item.quantity)
            total_amount += price.total_amount
            if not total_amount.is_finite() or not 0 <= total_amount <= MAX_ORDER_TOTAL:
                raise OrderAmountOutOfRangeERR()

            book.quantity -= item.quantity
            order_items.append(OrderItemModel(
                book_id=book.id,
                quantity=item.quantity,
                price=price.unit_price,
                source_cart_item_id=item.source_cart_item_id,
                source_cart_item_version=item.source_cart_item_version,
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
                stripe_checkout_attempt_id=str(uuid4()),
            ),
        )
        session = self.order_repository.session
        session.add(order)
        await session.flush()

        stripe_settings = settings.stripe
        reserved_at = await session.scalar(select(func.clock_timestamp()))
        expires_at = reserved_at + timedelta(minutes=stripe_settings.checkout_request_ttl_minutes)
        order.payment.stripe_checkout_request = {
            "mode": "payment",
            "payment_method_types": ["card"],
            "adaptive_pricing": {"enabled": False},
            "customer_email": user.email,
            "expires_at": int(expires_at.timestamp()),
            "line_items": line_items,
            "success_url": stripe_settings.success_url.format(order_id=order.id),
            "cancel_url": stripe_settings.cancel_url.format(order_id=order.id),
            "metadata": {
                "order_id": str(order.id),
                "payment_id": str(order.payment.id),
                "checkout_attempt_id": order.payment.stripe_checkout_attempt_id,
            },
        }
        return order
