from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    SmallInteger,
    UniqueConstraint,
    ForeignKey,
    func,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)
from app.user.db.postgres.models import UserModel
from app.core.db.models.base import Base
from app.core.db.models.mixins import IDMixin, TimestampMixin
from app.product.db.postgres.models.book import BookModel

class CartModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "carts"

    # foreign keys
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
    )

    # ORM relations
    user: Mapped["UserModel"] = relationship(back_populates="cart")
    items: Mapped[list["CartItemModel"]] = relationship(
        back_populates="cart",
        cascade="all, delete-orphan",
    )

class CartItemModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "cart_items"

    quantity: Mapped[int] = mapped_column(
        SmallInteger, 
        CheckConstraint("quantity > 0", name="ck_cart_items_quantity_positive"),
        default=1,
    )

    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"))
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="RESTRICT"))
    version: Mapped[UUID] = mapped_column(
        server_default=func.gen_random_uuid(),
        onupdate=func.gen_random_uuid(),
    )

    __table_args__ = (
        UniqueConstraint("cart_id", "book_id", name="uq_cart_book"),
    )

    cart: Mapped["CartModel"] = relationship(back_populates="items")
    book: Mapped["BookModel"] = relationship()
