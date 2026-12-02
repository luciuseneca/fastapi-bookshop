from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum

from app.order.db.models.order import OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.usecase.order.create_checkout import CreateOrderCheckout, checkout_result
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


class CheckoutStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    SESSION_EXPIRED = "session_expired"
    UNAVAILABLE = "unavailable"
    REFUND_REQUIRED = "refund_required"


@dataclass(frozen=True, slots=True)
class OrderCheckoutStatusDTO:
    order_id: int
    status: CheckoutStatus
    checkout_url: str | None = None
    can_retry_checkout: bool = False


class CustomerOrderCheckout:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        order_repository: OrderSQLAlchemyRepository,
        create_checkout: CreateOrderCheckout,
    ):
        self._transaction = transaction
        self._orders = order_repository
        self._create_checkout = create_checkout

    async def get(self, order_id: int, user_id: int) -> OrderCheckoutStatusDTO | None:
        async with self._transaction.root():
            order = await self._orders.get_by_id_for_customer(order_id, user_id, load_items=False)
        if order is None:
            return None

        payment = order.payment
        if payment is not None:
            if payment.status == PaymentStatusENUM.SUCCESS:
                status = (
                    CheckoutStatus.REFUND_REQUIRED
                    if order.status == OrderStatusENUM.REFUND_REQUIRED
                    else CheckoutStatus.PAID
                )
                return OrderCheckoutStatusDTO(order.id, status)
            if payment.stripe_checkout_expired:
                return OrderCheckoutStatusDTO(order.id, CheckoutStatus.SESSION_EXPIRED)
            if order.status == OrderStatusENUM.PENDING and payment.status == PaymentStatusENUM.PENDING:
                request = payment.stripe_checkout_request
                can_retry = (
                    payment.transaction_id is None
                    and payment.stripe_checkout_rejected_at is None
                    and request is not None
                    and request.get("expires_at", 0) > datetime.now(timezone.utc).timestamp()
                )
                return OrderCheckoutStatusDTO(
                    order.id, CheckoutStatus.PENDING, checkout_result(order).stripe_checkout_url, can_retry,
                )

        return OrderCheckoutStatusDTO(order.id, CheckoutStatus.UNAVAILABLE)

    async def retry(self, order_id: int, user_id: int) -> OrderCheckoutStatusDTO | None:
        current = await self.get(order_id, user_id)
        if current is not None and current.can_retry_checkout:
            await self._create_checkout.create(order_id)
            return await self.get(order_id, user_id)
        return current
