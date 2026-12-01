from enum import Enum as PyEnum, StrEnum
from app.core.db.models.base import Base
from app.core.db.models.mixins import IDMixin, TimestampMixin
from sqlalchemy.orm import (
    Mapped, mapped_column,
    relationship
)
from sqlalchemy import Boolean, Index, String, false, func
from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.models.review import ReviewModel
from app.support.models import pg_enum

class UserRoleENUM(str, PyEnum):
    CUSTOMER = "customer"
    MANAGER = "manager"
    ADMIN = "admin"


class OAuthProviderENUM(str, PyEnum):
    GOOGLE = "google"
    GITHUB = "github"


class UserStatusENUM(StrEnum):
    PENDING_VERIFICATION = "pending_verification"
    ACTIVE = "active"
    DISABLED = "disabled"


class UserModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(255))

    __table_args__ = (
        Index("ix_users_email_lower", func.lower(email), unique=True),
        Index("ix_users_oauth_provider_oauth_id", "oauth_provider", "oauth_id", unique=True),
    )

    username: Mapped[str] = mapped_column(String(150), unique=True, index=True)
    password: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[UserStatusENUM] = mapped_column(
        pg_enum(UserStatusENUM, name="user_status_enum"),
        default=UserStatusENUM.ACTIVE,
        nullable=False,
    )
    interests_onboarding_pending: Mapped[bool] = mapped_column(
        Boolean,
        server_default=false(),
        nullable=False,
    )
    oauth_provider: Mapped[OAuthProviderENUM | None] = mapped_column(
        pg_enum(OAuthProviderENUM, name="oauth_provider_enum"),
        nullable=True,
        index=True,
    )
    oauth_id: Mapped[str | None] = mapped_column(nullable=True)
    role: Mapped[UserRoleENUM] = mapped_column(
        pg_enum(UserRoleENUM, name="client_role_enum"),
        default=UserRoleENUM.CUSTOMER,
        nullable=False,
        index=True,
    )

    # ORM relations
    reviews: Mapped[list["ReviewModel"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="noload",
    )
    cart: Mapped["CartModel"] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        lazy="noload",
    )
    wishlist: Mapped[list["BookModel"]] = relationship(
        secondary="wishlists", 
        back_populates="wishlisted_by",
        lazy="noload",
    )
    orders: Mapped[list["OrderModel"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="noload",
    )
    addresses: Mapped[list["AddressModel"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="noload",
    )
    chats: Mapped[list["ChatModel"]] = relationship(
        "ChatModel",
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="ChatModel.user_id",
    )
    managed_chats: Mapped[list["ChatModel"]] = relationship(
        "ChatModel",
        back_populates="manager",
        foreign_keys="ChatModel.manager_id",
    )

    def __str__(self) -> str:
        return self.email

from app.order.db.models.cart import CartModel
from app.order.db.models.order import AddressModel, OrderModel
from app.support.models import ChatModel


# app/recommendations/models.py
from enum import Enum as PyEnum
from sqlalchemy import (
    BigInteger, String, Integer, JSON, 
    ForeignKey, Float
)
from sqlalchemy.orm import Mapped, mapped_column


class CustomerInterestModel(Base):
    __tablename__ = "customer_interests"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    category_id: Mapped[int] = mapped_column(
        ForeignKey("book_categories.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class CustomerEventENUM(str, PyEnum):
    VIEW          = "view"
    SEARCH        = "search"
    WISHLIST_ADD  = "wishlist_add"
    WISHLIST_DEL  = "wishlist_remove"
    CART_ADD      = "cart_add"
    CART_REMOVE   = "cart_remove"
    PURCHASE      = "purchase"
    RATING        = "rating"
    SHARE         = "share"
    PREVIEW       = "preview"


CUSTOMER_EVENT_WEIGHTS: dict[CustomerEventENUM, float] = {
    CustomerEventENUM.VIEW:         0.5,
    CustomerEventENUM.SEARCH:       0.3,
    CustomerEventENUM.WISHLIST_ADD: 1.5,
    CustomerEventENUM.WISHLIST_DEL: -0.5,
    CustomerEventENUM.CART_ADD:     2.0,
    CustomerEventENUM.CART_REMOVE:  -0.3,
    CustomerEventENUM.PURCHASE:     3.0,
    CustomerEventENUM.RATING:       0.0,   # рассчитывается отдельно
    CustomerEventENUM.SHARE:        1.2,
    CustomerEventENUM.PREVIEW:      0.8,
}


class CustomerEventModel(Base, IDMixin, TimestampMixin):
    """Лог всех пользовательских действий."""
    __tablename__ = "user_events"
    
    __table_args__ = (
        Index("ix_user_events_user_book", "user_id", "book_id"),
        Index("ix_user_events_user_type", "user_id", "event_type"),
        Index("ix_user_events_created", "created_at"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[CustomerEventENUM] = mapped_column(
        pg_enum(CustomerEventENUM, name="user_event_enum"),
        nullable=False,
    )
    # гибкое поле: rating value, search query, session_id и т.д.
    metada: Mapped[dict] = mapped_column(JSON, default=dict)
    # денормализация для аналитики без JOIN
    category_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    author_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weight: Mapped[float] = mapped_column(Float, default=0.5)
