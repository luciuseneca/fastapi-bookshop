from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Uuid, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.models.base import Base


class PaymentJobKind(StrEnum):
    CART = "cart"
    RECOMMENDATIONS = "recommendations"


class PaymentJobModel(Base):
    __tablename__ = "order_payment_jobs"

    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    attempts: Mapped[int] = mapped_column(server_default="0")
    # Legacy job payload. Cleanup now uses only snapshots saved with the order.
    cart_snapshot: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True))
    events_saved: Mapped[bool] = mapped_column(Boolean, server_default=false())
