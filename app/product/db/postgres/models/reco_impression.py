from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.models.base import Base


class BookRecoImpressionModel(Base):
    __tablename__ = "book_recommendation_impressions"
    __table_args__ = (
        Index("ix_book_rec_impressions_user_shown_at", "user_id", "shown_at"),
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True, index=True,
    )
    page: Mapped[int]
    position: Mapped[int]
    source: Mapped[str] = mapped_column(String(16))
    shown_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
