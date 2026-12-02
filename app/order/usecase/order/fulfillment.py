import logging

from app.order.db.models.fulfillment import OrderFulfillmentTransitionModel
from app.order.db.models.order import OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.observability import log_order_event
from app.order.usecase.order.operator import OperatorActionConflict, OperatorTargetNotFound, normalize_operator_reason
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
    *,
    author_id: int,
    reason: str,
) -> None:
    reason = normalize_operator_reason(reason)
    async with transaction.root():
        order = await orders.get_by_id_with_items(order_id, for_update=True, load_books=False)
        if order is None:
            raise OperatorTargetNotFound("Order does not exist.")
        if (
            target not in PREVIOUS_STATUS
            or order.status != PREVIOUS_STATUS[target]
            or order.payment is None
            or order.payment.status != PaymentStatusENUM.SUCCESS
        ):
            raise OperatorActionConflict(
                "Fulfillment requires a paid order. Mark it shipped before marking it delivered.",
            )
        payment_id = order.payment.id
        orders.add_fulfillment_transition(OrderFulfillmentTransitionModel(
            order_id=order_id,
            from_status=order.status.value,
            to_status=target.value,
            author_id=author_id,
            reason=reason,
        ))
        order.status = target

    log_order_event(logger, "fulfillment", outcome=target, order_id=order_id, payment_id=payment_id)
