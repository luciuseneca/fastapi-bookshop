import logging
from datetime import datetime, timezone

from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.observability import log_order_event
from app.order.usecase.order.operator import OperatorActionConflict, OperatorTargetNotFound, normalize_operator_reason
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

logger = logging.getLogger(__name__)


async def acknowledge_payment_review(
    transaction: SQLAlchemyTransaction,
    orders: OrderSQLAlchemyRepository,
    event_id: str,
    *,
    author_id: int,
    reason: str,
) -> None:
    reason = normalize_operator_reason(reason)
    async with transaction.root():
        review = await orders.lock_stripe_payment_review(event_id)
        if review is None:
            raise OperatorTargetNotFound("Payment review does not exist.")
        if review.reviewed_at is not None:
            raise OperatorActionConflict("Payment review has already been acknowledged.")
        review.reviewed_at = datetime.now(timezone.utc)
        review.reviewed_by = author_id
        review.reviewed_reason = reason

    log_order_event(logger, "payment_review", outcome="reviewed", event_id=event_id)
