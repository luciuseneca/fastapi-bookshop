from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.models.base import Base


OPERATOR_REASON_MAX_LENGTH = 500


class OrderFulfillmentTransitionModel(Base):
    __tablename__ = "order_fulfillment_transitions"
    __table_args__ = (
        CheckConstraint(
            "(from_status = 'paid' AND to_status = 'shipped') OR "
            "(from_status = 'shipped' AND to_status = 'delivered')",
            name="ck_order_fulfillment_transitions_allowed_statuses",
        ),
        CheckConstraint(
            "btrim(reason) <> ''",
            name="ck_order_fulfillment_transitions_reason",
        ),
    )

    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"), primary_key=True)
    from_status: Mapped[str] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20), primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    reason: Mapped[str] = mapped_column(String(OPERATOR_REASON_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
