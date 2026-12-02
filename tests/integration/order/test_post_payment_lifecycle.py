import hmac
import json
import logging
import secrets
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from dishka import make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqladmin import Admin
from sqladmin.authentication import AuthenticationBackend

from app.admin.order.views.order import OrderAdmin
from app.admin.order.views.payment_review import StripePaymentReviewAdmin
from app.order.api.routers.order import order_router, settings
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
    StripePaymentReviewModel,
    StripeWebhookEventModel,
)
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.usecase.order.reconcile import ReconcileOrderCheckout
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import UserModel
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh
from tests.integration.order.test_purchase_webhook import WebhookTestProvider


@pytest.fixture
def clean_redis():
    pass


async def make_order(session, *, paid: bool = False):
    customer = UserModel(email="payment-lifecycle@example.test", username="payment-lifecycle")
    book = BookModel(
        slug="payment-lifecycle", title="Payment lifecycle", price=10, quantity=7,
        author=AuthorModel(slug="payment-lifecycle", name="Lifecycle author"),
        category=BookCategoryModel(slug="payment-lifecycle", title="Lifecycle category"),
    )
    order = OrderModel(
        user=customer, total_amount=20, items=[OrderItemModel(book=book, price=10, quantity=2)],
        status=OrderStatusENUM.PAID if paid else OrderStatusENUM.PENDING,
    )
    payment = PaymentModel(
        order=order, amount=20, currency="USD", method=PaymentMethodENUM.CARD,
        status=PaymentStatusENUM.SUCCESS if paid else PaymentStatusENUM.PENDING,
        stripe_checkout_attempt_id=str(uuid4()),
        payment_intent_id="pi_lifecycle" if paid else None,
    )
    session.add(payment)
    await session.commit()
    return customer, order, payment, book


def signed_event(secret, event_id, event_type, obj):
    now = int(time.time())
    body = json.dumps({
        "id": event_id, "object": "event", "type": event_type, "created": now - 60,
        "data": {"object": obj},
    }).encode()
    digest = hmac.digest(secret.encode(), str(now).encode() + b"." + body, "sha256")
    return {"content": body, "headers": {"stripe-signature": f"t={now},v1={digest.hex()}"}}


@pytest_asyncio.fixture
async def webhook_client(db_session, monkeypatch):
    secret = secrets.token_hex(32)
    monkeypatch.setattr(settings.stripe, "webhook_secret", secret)
    reconciliation = ReconcileOrderCheckout(
        transaction=SQLAlchemyTransaction(db_session),
        order_repository=OrderSQLAlchemyRepository(db_session),
        book_repository=BookSQLAlchemyREPO(db_session),
        cart_repository=CartSQLAlchemyRepository(db_session),
        event_repository=CustomerEventSQLAlchemyREPO(db_session),
        profile_refresh=AsyncMock(spec=CustomerRecoProfileRefresh),
    )
    container = make_async_container(
        WebhookTestProvider(), context={ReconcileOrderCheckout: reconciliation},
    )
    app = FastAPI()
    app.include_router(order_router)
    setup_dishka(container, app)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, secret
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_refund_and_dispute_are_queued_without_mutating_order_or_stock(db_session, webhook_client, caplog):
    _, order, payment, book = await make_order(db_session, paid=True)
    client, secret = webhook_client
    refund = {
        "id": "re_lifecycle", "object": "refund", "payment_intent": {"id": payment.payment_intent_id},
        "charge": "ch_lifecycle", "amount": 500, "status": "succeeded", "currency": "usd",
        "metadata": {"private": "do-not-log-this-payload"},
    }
    dispute = {**refund, "id": "dp_lifecycle", "object": "dispute", "status": "needs_response"}
    dispute.pop("payment_intent")
    with caplog.at_level(logging.INFO, logger="app.order.usecase.order.reconcile"):
        for event_id, event_type, obj in (
            ("evt_refund", "refund.created", refund),
            ("evt_refund", "refund.created", refund),
            ("evt_dispute", "charge.dispute.created", dispute),
        ):
            response = await client.post("/orders/webhook", **signed_event(secret, event_id, event_type, obj))
            assert response.status_code == 200

    refund_item = await db_session.get(StripePaymentReviewModel, "evt_refund")
    assert (refund_item.object_id, refund_item.amount_minor, refund_item.currency) == ("re_lifecycle", 500, "USD")
    assert refund_item.payment_intent_id == payment.payment_intent_id
    assert (await db_session.get(StripeWebhookEventModel, "evt_refund")).outcome == "operator_review"
    dispute_item = await db_session.get(StripePaymentReviewModel, "evt_dispute")
    assert (dispute_item.provider_status, dispute_item.payment_intent_id) == ("needs_response", None)
    assert order.status == OrderStatusENUM.PAID
    assert payment.status == PaymentStatusENUM.SUCCESS
    assert book.quantity == 7
    assert "stripe_webhook_delay_seconds" in caplog.text
    assert "evt_refund" in caplog.text and '"outcome": "duplicate"' in caplog.text
    for private_value in ("re_lifecycle", "ch_lifecycle", "pi_lifecycle", "do-not-log-this-payload"):
        assert private_value not in caplog.text


@pytest.mark.asyncio
async def test_signed_async_failure_releases_reservation_once(db_session, webhook_client):
    _, order, payment, book = await make_order(db_session)
    client, secret = webhook_client
    checkout = {
        "id": "cs_lifecycle", "object": "checkout.session", "mode": "payment", "status": "complete",
        "payment_status": "unpaid", "currency": "usd", "amount_total": 2000, "payment_intent": "pi_lifecycle",
        "metadata": {
            "order_id": str(order.id), "payment_id": str(payment.id),
            "checkout_attempt_id": payment.stripe_checkout_attempt_id,
        },
    }
    for event_id, event_type in (
        ("evt_unpaid", "checkout.session.completed"),
        ("evt_failed", "checkout.session.async_payment_failed"),
        ("evt_failed", "checkout.session.async_payment_failed"),
    ):
        response = await client.post("/orders/webhook", **signed_event(secret, event_id, event_type, checkout))
        assert response.status_code == 200

    assert order.status == OrderStatusENUM.CANCELED
    assert payment.status == PaymentStatusENUM.FAILED
    assert book.quantity == 9
    assert (await db_session.get(StripeWebhookEventModel, "evt_failed")).outcome == "canceled"


@pytest.mark.asyncio
async def test_sqladmin_enforces_fulfillment_transitions_and_acknowledges_reviews(db_session, webhook_client):
    customer, order, payment, book = await make_order(db_session, paid=True)
    webhook, secret = webhook_client
    response = await webhook.post("/orders/webhook", **signed_event(secret, "evt_admin_review", "refund.created", {
        "id": "re_lifecycle", "object": "refund", "payment_intent": payment.payment_intent_id,
        "amount": 500, "status": "succeeded", "currency": "usd",
    }))
    assert response.status_code == 200

    class TestAdminAuth(AuthenticationBackend):
        async def authenticate(self, request):
            if request.headers.get("x-test-admin") != "1":
                return False
            request.session["admin_id"] = str(customer.id)
            return True

    app = FastAPI()
    admin = Admin(
        app,
        session_maker=async_sessionmaker(db_session.bind, join_transaction_mode="create_savepoint"),
        authentication_backend=TestAdminAuth(secret_key=secret),
    )
    admin.add_view(OrderAdmin)
    admin.add_view(StripePaymentReviewAdmin)
    order_path = f"/admin/{OrderAdmin.identity}/edit/{order.id}"
    review_path = f"/admin/{StripePaymentReviewAdmin.identity}/edit/evt_admin_review"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(order_path)).status_code == 302
        client.headers["x-test-admin"] = "1"
        assert (await client.get(order_path)).status_code == 200
        assert (await client.post(order_path, data={"status": "delivered"})).status_code == 400
        assert (await client.post(order_path, data={"status": "shipped"})).status_code == 302
        assert (await client.post(order_path, data={"status": "delivered"})).status_code == 302
        assert (await client.post(order_path, data={"status": "canceled"})).status_code == 400
        assert (await client.get(review_path)).status_code == 200
        assert (await client.post(review_path, data={"reviewed_at": "y"})).status_code == 302

    await db_session.refresh(order)
    assert order.status == OrderStatusENUM.DELIVERED
    assert payment.status == PaymentStatusENUM.SUCCESS
    assert book.quantity == 7
    review = await db_session.get(StripePaymentReviewModel, "evt_admin_review")
    assert review.reviewed_at is not None
    assert review.reviewed_by == customer.id
