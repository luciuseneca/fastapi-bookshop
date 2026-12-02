from datetime import datetime
from decimal import Decimal
from enum import Enum as PyEnum
from typing import Optional
from uuid import UUID
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship
)
from app.core.db.models.base import Base
from app.core.db.models.mixins import IDMixin, TimestampMixin
from app.order.db.models.fulfillment import OPERATOR_REASON_MAX_LENGTH
from app.product.db.postgres.models.book import BookModel
from app.support.models import pg_enum

class OrderStatusENUM(str, PyEnum):
    PENDING = "pending"
    PAID = "paid"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELED = "canceled"
    REFUND_REQUIRED = "refund_required"


class OrderItemModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint(
            "(source_cart_item_id IS NULL) = (source_cart_item_version IS NULL)",
            name="ck_order_items_source_cart",
        ),
    )

    quantity: Mapped[int] = mapped_column(
        Integer, 
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        default=1, 
    )
    price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), 
        CheckConstraint(
            "price >= 0 AND price <> NUMERIC 'NaN'",
            name="ck_order_items_price_nonnegative",
        ),
    )

    # The cart row may be removed independently of the order.
    source_cart_item_id: Mapped[int | None]
    source_cart_item_version: Mapped[UUID | None]

    # foreign keys
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT"),
        index=True, 
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="RESTRICT"), 
        index=True, 
    )
    
    # ORM relations
    order: Mapped["OrderModel"] = relationship(
        back_populates="items", 
        lazy="raise",
    )
    book: Mapped["BookModel"] = relationship(
        back_populates="order_items", 
        lazy="raise",
    )


class PaymentStatusENUM(str, PyEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"


class PaymentMethodENUM(str, PyEnum):
    CARD = "card"
    PAYPAL = "paypal"
    APPLE_PAY = "apple_pay"
    OTHER = "other"


class PaymentModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "payments"

    amount: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), 
        CheckConstraint(
            "amount >= 0 AND amount <> NUMERIC 'NaN'",
            name="ck_payments_amount_nonnegative",
        ),
    )
    currency: Mapped[str | None] = mapped_column(String(3))
    method: Mapped[PaymentMethodENUM] = mapped_column(
        pg_enum(PaymentMethodENUM, name="payment_method_enum"),
        nullable=False,
    )
    status: Mapped[PaymentStatusENUM] = mapped_column(
        pg_enum(PaymentStatusENUM, name="payment_status_enum"),
        default=PaymentStatusENUM.PENDING,
        nullable=False,
    )
    transaction_id: Mapped[str | None] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=True
    )
    payment_intent_id: Mapped[str | None] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=True,
    )
    stripe_checkout_request: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    stripe_checkout_url: Mapped[str | None] = mapped_column(Text)
    stripe_checkout_attempt_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    stripe_checkout_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stripe_checkout_rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stripe_checkout_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # None while the session's terminal state is unknown, False when complete.
    stripe_checkout_expired: Mapped[bool | None]
    stripe_reconciliation_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stripe_reconciliation_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stripe_reconciliation_token: Mapped[UUID | None] = mapped_column(Uuid)
    stripe_reconciliation_attempts: Mapped[int] = mapped_column(Integer, server_default="0")

    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        index=True,
    )

    # foreign keys
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT"),
        unique=True,
    )

    # ORM relations
    order: Mapped["OrderModel"] = relationship(
        back_populates="payment", 
        lazy="raise",
    )


class StripeWebhookEventModel(Base):
    __tablename__ = "stripe_webhook_events"

    event_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100))
    session_id: Mapped[str | None] = mapped_column(String(255))
    outcome: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StripePaymentReviewModel(Base):
    __tablename__ = "stripe_payment_reviews"
    __table_args__ = (
        CheckConstraint(
            "reviewed_reason IS NULL OR "
            "(reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL AND btrim(reviewed_reason) <> '')",
            name="ck_stripe_payment_reviews_audit",
        ),
    )

    event_id: Mapped[str] = mapped_column(ForeignKey("stripe_webhook_events.event_id"), primary_key=True)
    payment_intent_id: Mapped[str | None] = mapped_column(String(255))
    charge_id: Mapped[str | None] = mapped_column(String(255))
    object_id: Mapped[str] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(100))
    provider_status: Mapped[str] = mapped_column(String(80))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reviewed_reason: Mapped[str | None] = mapped_column(String(OPERATOR_REASON_MAX_LENGTH))


class AddressModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "addresses"

    city: Mapped[str] = mapped_column(String(100))
    street: Mapped[str] = mapped_column(String(255))
    country: Mapped[str] = mapped_column(String(100))
    postal_code: Mapped[Optional[str]] = mapped_column(String(20))

    # foreign keys
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), 
        index=True,
    )

    # ORM relations
    # Связь с заказами
    orders: Mapped[list["OrderModel"]] = relationship(
        back_populates="address",
        passive_deletes="all",
        lazy="raise"
    )

    user: Mapped["UserModel"] = relationship(
        back_populates="addresses",
        lazy="raise"
    )


class OrderModel(Base, IDMixin, TimestampMixin):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_orders_user_id_idempotency_key"),
    )

    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))

    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), 
        CheckConstraint(
            "total_amount >= 0 AND total_amount <> NUMERIC 'NaN'",
            name="ck_orders_total_amount_nonnegative",
        ),
    )
    status: Mapped[OrderStatusENUM] = mapped_column(
        pg_enum(OrderStatusENUM, name="order_status_enum"),
        default=OrderStatusENUM.PENDING,
        nullable=False,
        index=True,
    )

    # foreign keys
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
    )
    address_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("addresses.id", ondelete="RESTRICT"), 
    )

    # ORM relations
    user: Mapped["UserModel"] = relationship(
        back_populates="orders", 
        lazy="raise",
    )
    address: Mapped["AddressModel"] = relationship(
        back_populates="orders", 
        lazy="raise",
    )
    items: Mapped[list["OrderItemModel"]] = relationship(
        back_populates="order",
        passive_deletes="all",
        lazy="raise",
    )
    payment: Mapped["PaymentModel"] = relationship(
        back_populates="order",
        passive_deletes="all",
        lazy="raise",
    )


from app.user.db.postgres.models import UserModel
