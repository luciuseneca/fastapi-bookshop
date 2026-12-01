import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.db.postgres import db_helper
from app.order.api.routers.order import order_router, settings
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
)
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.user.db.postgres.models import CustomerEventENUM, CustomerEventModel, UserModel
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh


class WebhookTestProvider(Provider):
    refresh = from_context(CustomerRecoProfileRefresh, scope=Scope.APP)


@pytest.fixture
def clean_redis():
    pass


@pytest.mark.asyncio
async def test_stripe_webhook_records_only_confirmed_purchases(db_session, monkeypatch):
    customer = UserModel(email="webhook-reader@example.test", username="webhook-reader")
    price = Decimal("10.00")
    book = BookModel(
        slug="webhook-book", title="Webhook book", price=price,
        author=AuthorModel(slug="webhook-author", name="Webhook author"),
        category=BookCategoryModel(slug="webhook-category", title="Webhook category"),
    )
    item = OrderItemModel(book=book, price=price, quantity=3)
    order = OrderModel(user=customer, total_amount=price * item.quantity, items=[item])
    payment = PaymentModel(order=order, amount=order.total_amount, method=PaymentMethodENUM.CARD)
    db_session.add(payment)
    await db_session.flush()

    refresh = AsyncMock(spec=CustomerRecoProfileRefresh)
    container = make_async_container(WebhookTestProvider(), context={CustomerRecoProfileRefresh: refresh})
    app = FastAPI()
    app.include_router(order_router)
    setup_dishka(container, app)

    async def use_db_session():
        return db_session

    app.dependency_overrides[db_helper.session_getter] = use_db_session
    webhook_secret = secrets.token_hex(32)
    monkeypatch.setattr(settings.stripe, "webhook_secret", webhook_secret)
    event_time = int(time.time()) - 86_400

    def signed_event(payment_status: str) -> tuple[bytes, dict[str, str]]:
        body = json.dumps({
            "object": "event",
            "type": "checkout.session.completed",
            "created": event_time,
            "data": {"object": {
                "object": "checkout.session",
                "payment_status": payment_status,
                "payment_intent": "pi_purchase_webhook_test",
                "metadata": {"order_id": str(order.id), "payment_id": str(payment.id)},
            }},
        }).encode()
        delivered_at = str(int(time.time()))
        digest = hmac.digest(webhook_secret.encode(), delivered_at.encode() + b"." + body, "sha256")
        return body, {"stripe-signature": f"t={delivered_at},v1={digest.hex()}"}

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            body, headers = signed_event("unpaid")
            response = await client.post("/orders/webhook", content=body, headers=headers)
            assert response.status_code == 200
            assert order.status == OrderStatusENUM.PENDING

            body, headers = signed_event("paid")
            invalid_headers = {"stripe-signature": f"t={int(time.time())},v1=invalid"}
            response = await client.post("/orders/webhook", content=body, headers=invalid_headers)
            assert response.status_code == 400
            assert order.status == OrderStatusENUM.PENDING

            for _ in range(2):
                response = await client.post("/orders/webhook", content=body, headers=headers)
                assert response.status_code == 200

        events = await db_session.scalars(select(CustomerEventModel).where(
            CustomerEventModel.user_id == customer.id,
            CustomerEventModel.event_type == CustomerEventENUM.PURCHASE,
        ))
        event = events.one()
        assert order.status == OrderStatusENUM.PAID
        assert payment.paid_at == event.created_at == datetime.fromtimestamp(event_time, tz=timezone.utc)
        assert payment.payment_intent_id == "pi_purchase_webhook_test"
        assert event.metada["order_item_id"] == item.id
        refresh.after_events_saved.assert_awaited_once_with(customer.id)
    finally:
        await container.close()
