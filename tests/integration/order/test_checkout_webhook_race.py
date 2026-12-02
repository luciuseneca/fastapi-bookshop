import hmac
import json
import secrets
import time
from unittest.mock import AsyncMock

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.order.api.routers.order import order_router, settings
from app.order.db.models.order import OrderStatusENUM, PaymentModel, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.usecase.order.reconcile import ReconcileOrderCheckout
from app.product.db.postgres.models import BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh
from tests.integration.order.test_checkout_intent import buy_books, committed_shop, create_order_data


class WebhookProvider(Provider):
    reconciliation = from_context(ReconcileOrderCheckout, scope=Scope.APP)


@pytest.mark.asyncio
async def test_webhook_confirms_checkout_before_create_response_is_saved(engine, committed_shop, monkeypatch):
    customer_id, book_id = committed_shop
    webhook_secret = secrets.token_hex(32)
    monkeypatch.setattr(settings.stripe, "webhook_secret", webhook_secret)

    async def create_checkout(payment_id: int, request: dict) -> StripeCheckout:
        async with AsyncSession(engine, expire_on_commit=False) as webhook_session:
            async with webhook_session.begin():
                payment = await webhook_session.get(PaymentModel, payment_id)
            assert payment.transaction_id is None
            assert payment.stripe_checkout_attempt_id == request["metadata"]["checkout_attempt_id"]
            assert payment.stripe_checkout_request == request

            profile_refresh = AsyncMock(spec=CustomerRecoProfileRefresh)
            reconciliation = ReconcileOrderCheckout(
                transaction=SQLAlchemyTransaction(webhook_session),
                order_repository=OrderSQLAlchemyRepository(webhook_session),
                book_repository=BookSQLAlchemyREPO(webhook_session),
                cart_repository=CartSQLAlchemyRepository(webhook_session),
                event_repository=CustomerEventSQLAlchemyREPO(webhook_session),
                profile_refresh=profile_refresh,
            )
            webhook_app = FastAPI()
            webhook_app.include_router(order_router)
            container = make_async_container(
                WebhookProvider(), context={ReconcileOrderCheckout: reconciliation},
            )
            setup_dishka(container, webhook_app)

            session_data = {
                "object": "checkout.session",
                "id": "cs_paid_before_create_response",
                "mode": request["mode"],
                "metadata": request["metadata"],
                "status": "complete",
                "payment_status": "paid",
                "amount_total": 2998,
                "currency": payment.currency.lower(),
                "payment_intent": "pi_paid_before_create_response",
            }
            timestamp = int(time.time())
            body = json.dumps({
                "object": "event",
                "id": "evt_paid_before_create_response",
                "type": "checkout.session.completed",
                "created": timestamp,
                "data": {"object": session_data},
            }).encode()
            signature = hmac.digest(webhook_secret.encode(), f"{timestamp}.".encode() + body, "sha256")
            try:
                async with AsyncClient(transport=ASGITransport(app=webhook_app), base_url="http://test") as client:
                    response = await client.post("/orders/webhook", content=body, headers={
                        "stripe-signature": f"t={timestamp},v1={signature.hex()}",
                    })
                assert response.status_code == 200
                profile_refresh.after_events_saved.assert_awaited_once_with(customer_id)
            finally:
                await container.close()

        checkout = StripeCheckout.from_payload({
            **session_data, "status": "open", "payment_status": "unpaid", "url": "https://checkout.stripe.test/race",
        })
        assert checkout is not None
        return checkout

    create = AsyncMock(side_effect=create_checkout)
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        purchase = buy_books(session)
        order_data = create_order_data(book_id, 2)
        first = await purchase.buy(customer_id, order_data, idempotency_key="checkout-webhook-race")
        replay = await purchase.buy(customer_id, order_data, idempotency_key="checkout-webhook-race")
        assert first == replay
        assert first.order_status == OrderStatusENUM.PAID
        assert first.payment_status == PaymentStatusENUM.SUCCESS
        assert first.stripe_checkout_url is None
        assert (await session.get(BookModel, book_id)).quantity == 8
        assert (await session.get(PaymentModel, first.payment_id)).transaction_id == "cs_paid_before_create_response"
        create.assert_awaited_once()
