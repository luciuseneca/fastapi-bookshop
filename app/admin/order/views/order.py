from datetime import datetime

from starlette.requests import Request
from sqladmin import ModelView
from app.admin.column_type_formatters import datetime_format
from app.admin.order.filters import (
    OrderStatusFilter,
    PaymentMethodFilter,
    PaymentStatusFilter,
)
from app.order.db.models.order import (
    AddressModel,
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentModel,
)
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.usecase.order.fulfillment import update_fulfillment
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


class OrderAdmin(ModelView, model=OrderModel):
    name = "Order"
    name_plural = "Orders"
    icon = "fa-solid fa-box"
    identity = "order"
    can_create = False
    can_delete = False

    admin_ignored_fields = [
        "items",
        "payment",
        "user",
        "address",
    ]

    column_labels = {
        OrderModel.user_id: "user ID",
        OrderModel.address_id: "address ID",
        OrderModel.total_amount: "total",
        OrderModel.created_at: "created at",
        OrderModel.updated_at: "updated at",
    }
    column_type_formatters = {
        datetime: datetime_format
    }

    # list
    column_list = [
        OrderModel.id,
        OrderModel.user_id,
        OrderModel.total_amount,
        OrderModel.status,
        OrderModel.address_id,
        OrderModel.created_at,
        OrderModel.updated_at,
    ]
    column_searchable_list = [
        OrderModel.id,
        OrderModel.user_id,
    ]
    column_sortable_list = [
        OrderModel.total_amount,
        OrderModel.created_at,
    ]
    column_filters = [OrderStatusFilter()]

    page_size = 25
    page_size_options = [25, 50, 100, 200]

    # detail
    column_details_exclude_list = [
        OrderModel.items,
        OrderModel.payment,
        OrderModel.idempotency_key,
        OrderModel.request_fingerprint,
    ]

    form_columns = [OrderModel.status]
    form_args = {
        "status": {
            "description": "Set shipped after dispatch, then delivered after receipt.",
            "coerce": lambda value: OrderStatusENUM(value).value,
        },
    }

    async def update_model(self, request: Request, pk: str, data: dict) -> OrderModel:
        async with self.session_maker(expire_on_commit=False) as session:
            return await update_fulfillment(
                SQLAlchemyTransaction(session), OrderSQLAlchemyRepository(session),
                int(pk), OrderStatusENUM(data["status"]),
            )


class OrderItemAdmin(ModelView, model=OrderItemModel):
    name = "Order Item"
    name_plural = "Order Items"
    icon = "fa-solid fa-boxes-stacked"
    identity = "order_item"
    can_create = False
    can_edit = False
    can_delete = False

    admin_ignored_fields = ["order", "book"]

    column_labels = {
        OrderItemModel.order_id: "order ID",
        OrderItemModel.book_id: "book ID",
        OrderItemModel.created_at: "created at",
        OrderItemModel.updated_at: "updated at",
    }
    column_type_formatters = {
        datetime: datetime_format
    }

    # list
    column_list = [
        OrderItemModel.id,
        OrderItemModel.order_id,
        OrderItemModel.book_id,
        OrderItemModel.quantity,
        OrderItemModel.price,
        OrderItemModel.created_at,
        OrderItemModel.updated_at,
    ]
    column_searchable_list = [
        OrderItemModel.id,
        OrderItemModel.order_id,
        OrderItemModel.book_id,
    ]
    column_sortable_list = [
        OrderItemModel.quantity,
        OrderItemModel.price,
        OrderItemModel.created_at,
    ]

    page_size = 25
    page_size_options = [25, 50, 100, 200]


class PaymentAdmin(ModelView, model=PaymentModel):
    name = "Payment"
    name_plural = "Payments"
    icon = "fa-solid fa-credit-card"
    identity = "payment"
    can_create = False
    can_edit = False
    can_delete = False

    admin_ignored_fields = [
        "order", "stripe_checkout_attempt_id", "stripe_checkout_started_at", "stripe_checkout_rejected_at",
        "stripe_reconciliation_token", "stripe_reconciliation_lease_until", "stripe_checkout_request",
        "stripe_checkout_url",
    ]

    column_labels = {
        PaymentModel.order_id: "order ID",
        PaymentModel.transaction_id: "transaction ID",
        PaymentModel.payment_intent_id: "payment intent ID",
        PaymentModel.paid_at: "paid at",
        PaymentModel.created_at: "created at",
        PaymentModel.updated_at: "updated at",
    }
    column_type_formatters = {
        datetime: datetime_format
    }

    # list
    column_list = [
        PaymentModel.id,
        PaymentModel.order_id,
        PaymentModel.amount,
        PaymentModel.currency,
        PaymentModel.method,
        PaymentModel.status,
        PaymentModel.transaction_id,
        PaymentModel.payment_intent_id,
        PaymentModel.paid_at,
        PaymentModel.created_at,
        PaymentModel.updated_at,
    ]
    column_searchable_list = [
        PaymentModel.id,
        PaymentModel.order_id,
        PaymentModel.transaction_id,
        PaymentModel.payment_intent_id,
    ]
    column_sortable_list = [
        PaymentModel.amount,
        PaymentModel.created_at,
    ]
    column_filters = [
        PaymentStatusFilter(),
        PaymentMethodFilter(),
    ]

    column_details_list = column_list + [
        PaymentModel.stripe_checkout_expires_at,
        PaymentModel.stripe_reconciliation_next_at,
        PaymentModel.stripe_reconciliation_attempts,
    ]

    page_size = 25
    page_size_options = [25, 50, 100, 200]


class AddressAdmin(ModelView, model=AddressModel):
    name = "Address"
    name_plural = "Addresses"
    icon = "fa-solid fa-location-dot"
    identity = "address"

    admin_ignored_fields = [
        "orders",
    ]

    column_labels = {
        AddressModel.user_id: "user ID",
        AddressModel.postal_code: "postal code",
        AddressModel.created_at: "created at",
        AddressModel.updated_at: "updated at",
    }
    column_type_formatters = {
        datetime: datetime_format
    }

    # list
    column_list = [
        AddressModel.id,
        AddressModel.user_id,
        AddressModel.country,
        AddressModel.city,
        AddressModel.street,
        AddressModel.postal_code,
        AddressModel.created_at,
        AddressModel.updated_at,
    ]
    column_searchable_list = [
        AddressModel.id,
        AddressModel.user_id,
        AddressModel.city,
        AddressModel.street,
    ]
    column_sortable_list = [
        AddressModel.country,
        AddressModel.city,
        AddressModel.created_at,
    ]

    page_size = 25
    page_size_options = [25, 50, 100, 200]

    # detail
    column_details_exclude_list = [
        AddressModel.orders,
    ]

    # form
    form_columns = [
        AddressModel.city,
        AddressModel.street,
        AddressModel.country,
        AddressModel.postal_code,
        AddressModel.user,
    ]

    form_ajax_refs = {
        "user": {
            "fields": ("email",),
            "order_by": "id",
            "limit": 5,
        },
    }
