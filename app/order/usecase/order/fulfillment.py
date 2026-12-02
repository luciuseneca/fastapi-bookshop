import logging

from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.observability import log_order_event
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

logger = logging.getLogger(__name__)

PREVIOUS_STATUS = {
    OrderStatusENUM.SHIPPED: OrderStatusENUM.PAID,
    OrderStatusENUM.DELIVERED: OrderStatusENUM.SHIPPED,
}


async def update_fulfillment(
    transaction: SQLAlchemyTransaction,
    orders: OrderSQLAlchemyRepository,
    order_id: int,
    target: OrderStatusENUM,
) -> OrderModel:
    async with transaction.root():
        order = await orders.get_by_id_with_items(order_id, for_update=True, load_books=False)
        if order is None:
            raise ValueError("Order does not exist.")
        changed = order.status != target
        if changed:
            if (
                target not in PREVIOUS_STATUS
                or order.status != PREVIOUS_STATUS[target]
                or order.payment is None
                or order.payment.status != PaymentStatusENUM.SUCCESS
            ):
                raise ValueError("Fulfillment requires a paid order. Mark it shipped before marking it delivered.")
            order.status = target

    if changed:
        log_order_event(logger, "fulfillment", outcome=target, order_id=order.id, payment_id=order.payment.id)
    return order
