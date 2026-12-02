import hmac
import json
import logging
import re
import secrets
import time
from uuid import uuid4

import pytest
import pytest_asyncio
from dishka import make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqladmin import Admin
from sqladmin.authentication import AuthenticationBackend

from app.admin.order.views.order import OrderAdmin, OrderItemAdmin, PaymentAdmin
from app.admin.order.views.payment_review import StripePaymentReviewAdmin
from app.order.api.routers.order import order_router, settings
from app.order.db.models.fulfillment import OrderFulfillmentTransitionModel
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
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobSQLAlchemyRepository
from app.order.usecase.order.fulfillment import update_fulfillment
from app.order.usecase.order.reconcile import ReconcileOrderCheckout
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import UserModel, UserRoleENUM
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
        payment_jobs=PaymentJobSQLAlchemyRepository(db_session),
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
async def test_sqladmin_protects_financial_records_and_audits_operator_actions(db_session, webhook_client, caplog):
    customer, order, payment, book = await make_order(db_session, paid=True)
    order_item = order.items[0]
    operator = UserModel(email="payment-operator@example.test", username="payment-operator", role=UserRoleENUM.ADMIN)
    db_session.add(operator)
    await db_session.commit()

    webhook, secret = webhook_client
    event_id = "evt_admin_review"
    response = await webhook.post("/orders/webhook", **signed_event(secret, event_id, "refund.created", {
        "id": "re_lifecycle", "object": "refund", "payment_intent": payment.payment_intent_id,
        "amount": 500, "status": "succeeded", "currency": "usd",
    }))
    assert response.status_code == 200

    class TestAdminAuth(AuthenticationBackend):
        async def authenticate(self, request):
            if request.headers.get("x-test-admin") != "1":
                return False
            request.session["admin_id"] = str(operator.id)
            return True

    app = FastAPI()
    admin = Admin(
        app,
        session_maker=async_sessionmaker(db_session.bind, join_transaction_mode="create_savepoint"),
        authentication_backend=TestAdminAuth(secret_key=secret),
        templates_dir="app/templates",
    )
    for view in (OrderAdmin, OrderItemAdmin, PaymentAdmin, StripePaymentReviewAdmin):
        admin.add_view(view)
    order_path = f"/admin/{OrderAdmin.identity}"
    order_details = f"{order_path}/details/{order.id}"
    ship = f"{order_path}/fulfillment/{order.id}/ship"
    deliver = f"{order_path}/fulfillment/{order.id}/deliver"
    review_path = f"/admin/{StripePaymentReviewAdmin.identity}"
    review_details = f"{review_path}/details/{event_id}"
    acknowledge = f"{review_path}/acknowledge/{event_id}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(order_details)).status_code == 302
        assert (await client.post(ship, data={"reason": "Dispatched"})).status_code == 302
        assert (await client.post(acknowledge, data={"reason": "Checked"})).status_code == 302

        client.headers["x-test-admin"] = "1"
        for view, pk in (
            (OrderAdmin, order.id),
            (OrderItemAdmin, order_item.id),
            (PaymentAdmin, payment.id),
            (StripePaymentReviewAdmin, event_id),
        ):
            view_path = f"/admin/{view.identity}"
            assert (await client.post(f"{view_path}/create", data={"status": "canceled"})).status_code == 403
            assert (await client.post(f"{view_path}/edit/{pk}", data={"status": "canceled"})).status_code == 403
            assert (await client.delete(f"{view_path}/delete", params={"pks": pk})).status_code == 403
            assert (await client.post(f"{view_path}/import")).status_code == 403

        details = await client.get(order_details)
        assert details.status_code == 200
        assert "Mark shipped" in details.text
        assert f'action="http://test{ship}"' in details.text
        assert "Mark delivered" not in details.text
        csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', details.text).group(1)

        assert (await client.get(ship)).status_code == 405
        assert (await client.post(ship, data={"reason": "Dispatched"})).status_code == 403
        assert (await client.post(ship, data={"csrf_token": "wrong", "reason": "Dispatched"})).status_code == 403
        form = {"csrf_token": csrf_token, "reason": "Dispatched", "author_id": customer.id, "status": "canceled"}
        assert (await client.post(f"{order_path}/fulfillment/{order.id}/cancel", data=form)).status_code == 404
        assert (await client.post(deliver, data=form)).status_code == 409
        assert (await client.post(ship, data=dict(form, reason="  "))).status_code == 400
        assert (await client.post(ship, data=dict(form, reason="a" * 501))).status_code == 400
        assert (await client.post(ship, data=form)).status_code == 303
        assert (await client.post(ship, data=dict(form, reason="Replay"))).status_code == 409
        details = await client.get(order_details)
        assert "Mark delivered" in details.text
        assert "Dispatched" in details.text
        assert "Mark shipped" not in details.text
        assert (await client.post(deliver, data=dict(form, reason="Delivery confirmed"))).status_code == 303

        details = await client.get(review_details)
        assert details.status_code == 200
        assert "Mark reviewed" in details.text
        assert (await client.post(acknowledge, data={"reason": "Checked"})).status_code == 403
        with caplog.at_level(logging.INFO):
            assert (await client.post(acknowledge, data=dict(form, reason="  Checked in <Stripe>  "))).status_code == 303
        assert (await client.post(acknowledge, data=dict(form, reason="Replay"))).status_code == 409
        details = await client.get(review_details)
        assert details.status_code == 200
        assert "Mark reviewed" not in details.text
        assert "Checked in &lt;Stripe&gt;" in details.text
        assert "Checked in <Stripe>" not in caplog.text

    await db_session.refresh(order)
    assert order.status == OrderStatusENUM.DELIVERED
    assert payment.status == PaymentStatusENUM.SUCCESS
    assert book.quantity == 7
    transitions = await db_session.scalars(
        select(OrderFulfillmentTransitionModel)
        .where(OrderFulfillmentTransitionModel.order_id == order.id)
        .order_by(OrderFulfillmentTransitionModel.created_at, OrderFulfillmentTransitionModel.from_status),
    )
    assert [(row.from_status, row.to_status, row.author_id, row.reason) for row in transitions] == [
        ("paid", "shipped", operator.id, "Dispatched"),
        ("shipped", "delivered", operator.id, "Delivery confirmed"),
    ]
    review = await db_session.get(StripePaymentReviewModel, event_id)
    assert review.reviewed_at is not None
    assert review.reviewed_by == operator.id
    assert review.reviewed_reason == "Checked in <Stripe>"


@pytest.mark.asyncio
async def test_fulfillment_rolls_back_if_its_audit_cannot_be_saved(db_session):
    _, order, _, _ = await make_order(db_session, paid=True)
    order_id = order.id
    with pytest.raises(IntegrityError):
        await update_fulfillment(
            SQLAlchemyTransaction(db_session), OrderSQLAlchemyRepository(db_session),
            order_id, OrderStatusENUM.SHIPPED, author_id=-1, reason="Dispatched",
        )

    order = await db_session.get(OrderModel, order_id)
    assert order.status == OrderStatusENUM.PAID
    assert await db_session.get(OrderFulfillmentTransitionModel, (order_id, "shipped")) is None
