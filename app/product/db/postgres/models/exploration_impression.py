from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.models.base import Base


class BookExplorationImpressionModel(Base):
    __tablename__ = "book_exploration_impressions"
    __table_args__ = (
        Index("ix_book_exploration_impressions_shown_at", "shown_at"),
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True, index=True,
    )
    variant: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(24))
    shown_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
