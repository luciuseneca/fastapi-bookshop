import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.order.api.routers.order import order_router, settings
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    StripeWebhookEventModel,
)
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobSQLAlchemyRepository
from app.order.usecase.order.reconcile import ReconcileOrderCheckout
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import CustomerEventENUM, CustomerEventModel, UserModel, UserStatusENUM
from tests.integration.order.test_purchase_recommendations import run_payment_jobs


class WebhookTestProvider(Provider):
    reconciliation = from_context(ReconcileOrderCheckout, scope=Scope.APP)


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
    payment = PaymentModel(
        order=order, amount=order.total_amount, method=PaymentMethodENUM.CARD,
        currency="USD", stripe_checkout_attempt_id=str(uuid4()),
    )
    db_session.add(payment)
    await db_session.commit()

    payment_jobs = PaymentJobSQLAlchemyRepository(db_session)
    cart_repository = CartSQLAlchemyRepository(db_session)
    reconciliation = ReconcileOrderCheckout(
        transaction=SQLAlchemyTransaction(db_session),
        order_repository=OrderSQLAlchemyRepository(db_session),
        book_repository=BookSQLAlchemyREPO(db_session),
        cart_repository=cart_repository,
        payment_jobs=payment_jobs,
    )
    container = make_async_container(
        WebhookTestProvider(), context={ReconcileOrderCheckout: reconciliation},
    )
    app = FastAPI()
    app.include_router(order_router)
    setup_dishka(container, app)

    webhook_secret = secrets.token_hex(32)
    monkeypatch.setattr(settings.stripe, "webhook_secret", webhook_secret)
    event_time = int(time.time()) - 86_400
    metadata = {
        "order_id": str(order.id), "payment_id": str(payment.id),
        "checkout_attempt_id": payment.stripe_checkout_attempt_id,
    }
    user_id, item_id = customer.id, item.id

    def signed_event(
        event_id: str,
        payment_status: str,
        *,
        event_type: str = "checkout.session.completed",
        session_status: str = "complete",
        **session_overrides,
    ) -> tuple[bytes, dict[str, str]]:
        body = json.dumps({
            "object": "event",
            "id": event_id,
            "type": event_type,
            "created": event_time,
            "data": {"object": {
                "object": "checkout.session",
                "id": "cs_purchase_webhook_test",
                "mode": "payment",
                "status": session_status,
                "amount_total": 3000,
                "currency": "usd",
                "payment_status": payment_status,
                "payment_intent": "pi_purchase_webhook_test",
                "metadata": metadata,
                **session_overrides,
            }},
        }).encode()
        delivered_at = str(int(time.time()))
        digest = hmac.digest(webhook_secret.encode(), delivered_at.encode() + b"." + body, "sha256")
        return body, {"stripe-signature": f"t={delivered_at},v1={digest.hex()}"}

    try:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            body, headers = signed_event("evt_unpaid", "unpaid")
            response = await client.post("/orders/webhook", content=body, headers=headers)
            assert response.status_code == 200
            assert order.status == OrderStatusENUM.PENDING

            failures = {
                "evt_bad_metadata": ({"metadata": None}, "invalid_order_metadata"),
                "evt_out_of_range": ({"metadata": {**metadata, "order_id": "2147483648"}}, "invalid_order_metadata"),
                "evt_unknown_order": ({"metadata": {**metadata, "order_id": "2147483647"}}, "unknown_order"),
                "evt_bad_payment": ({"metadata": {**metadata, "payment_id": "2147483647"}}, "payment_mismatch"),
                "evt_bad_attempt": ({"metadata": {**metadata, "checkout_attempt_id": "another-attempt"}}, "attempt_mismatch"),
                "evt_bad_amount": ({"amount_total": 2999}, "amount_mismatch"),
                "evt_bad_currency": ({"currency": "eur"}, "currency_mismatch"),
                "evt_bad_mode": ({"mode": "subscription"}, "mode_mismatch"),
            }
            for event_id, (fields, reason) in failures.items():
                invalid_body, valid_headers = signed_event(event_id, "paid", **fields)
                response = await client.post("/orders/webhook", content=invalid_body, headers=valid_headers)
                assert response.status_code == 200
                async with db_session.begin():
                    assert (await db_session.get(StripeWebhookEventModel, event_id)).outcome == reason
                assert order.status == OrderStatusENUM.PENDING

            body, headers = signed_event("evt_paid", "paid")
            response = await client.post("/orders/webhook", content=body)
            assert response.status_code == 400
            invalid_headers = {"stripe-signature": f"t={int(time.time())},v1=invalid"}
            response = await client.post("/orders/webhook", content=body, headers=invalid_headers)
            assert response.status_code == 400
            assert order.status == OrderStatusENUM.PENDING
            async with db_session.begin():
                assert await db_session.get(StripeWebhookEventModel, "evt_paid") is None

            with monkeypatch.context() as faults:
                def fail_to_enqueue(order_id, cart_snapshot):
                    raise RuntimeError("payment job write failed")

                faults.setattr(payment_jobs, "enqueue", fail_to_enqueue)
                response = await client.post("/orders/webhook", content=body, headers=headers)
                assert response.status_code == 500
            async with db_session.begin():
                assert await db_session.scalar(select(StripeWebhookEventModel.event_id).where(
                    StripeWebhookEventModel.event_id == "evt_paid",
                )) is None
                await db_session.refresh(order)
                customer.status = UserStatusENUM.DISABLED
            assert order.status == OrderStatusENUM.PENDING

            for _ in range(2):
                response = await client.post("/orders/webhook", content=body, headers=headers)
                assert response.status_code == 200

            body, headers = signed_event(
                "evt_other_session", "unpaid", event_type="checkout.session.expired",
                session_status="expired", id="cs_other_checkout",
            )
            response = await client.post("/orders/webhook", content=body, headers=headers)
            assert response.status_code == 200
            async with db_session.begin():
                assert (await db_session.get(StripeWebhookEventModel, "evt_other_session")).outcome == "session_mismatch"
                assert (await db_session.get(StripeWebhookEventModel, "evt_paid")).outcome == "paid"

        refresh = await run_payment_jobs(db_session)
        events = await db_session.scalars(select(CustomerEventModel).where(
            CustomerEventModel.user_id == user_id,
            CustomerEventModel.event_type == CustomerEventENUM.PURCHASE,
        ))
        event = events.one()
        assert order.status == OrderStatusENUM.PAID
        assert payment.paid_at == event.created_at == datetime.fromtimestamp(event_time, tz=timezone.utc)
        assert payment.payment_intent_id == "pi_purchase_webhook_test"
        assert payment.transaction_id == "cs_purchase_webhook_test"
        assert payment.currency == "USD"
        assert event.metada["order_item_id"] == item_id
        refresh.rebuild_after_purchase.assert_awaited_once_with(user_id)
    finally:
        await container.close()
