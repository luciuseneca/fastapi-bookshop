from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from dishka import Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.app_factory import setup_static
from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER, AUTHORIZED_MANAGER
from app.core.error_handlers import register_error_handlers
from app.order.api.routers.order import order_router
from app.order.api.routers.pages import order_pages_router
from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentMethodENUM, PaymentModel, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.usecase.order.create_checkout import CreateOrderCheckout
from app.order.usecase.order.customer_checkout import CustomerOrderCheckout
from app.order.usecase.order.reconcile import ReconcileOrderCheckout, ReconciliationOutcome
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api import dependencies
from app.user.db.postgres.models import UserModel
from app.user.dto.customer.authorized import CustomerAuthorizedDTO


CHECKOUT_URL = "https://checkout.stripe.test/resumable"
OWNER = {"Authorization": "Bearer checkout-owner"}
OTHER = {"Authorization": "Bearer checkout-other"}


class CheckoutStatusTestProvider(Provider):
    connection = from_context(AsyncConnection, scope=Scope.APP)
    stripe = from_context(StripeCheckoutGateway, scope=Scope.APP)
    transaction = provide(SQLAlchemyTransaction, scope=Scope.REQUEST)
    books = provide(BookSQLAlchemyREPO, scope=Scope.REQUEST)
    orders = provide(OrderSQLAlchemyRepository, scope=Scope.REQUEST)
    create_checkout = provide(CreateOrderCheckout, scope=Scope.REQUEST)
    customer_checkout = provide(CustomerOrderCheckout, scope=Scope.REQUEST)

    @provide(scope=Scope.REQUEST)
    async def session(self, connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
        async with AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint",
        ) as session:
            yield session


@pytest_asyncio.fixture
async def checkout_status_client(db_session, monkeypatch, stripe_create):
    owner = UserModel(username="status-owner", email="status-owner@example.test")
    other = UserModel(username="status-other", email="status-other@example.test")
    db_session.add_all([owner, other])
    await db_session.flush()
    order = OrderModel(
        user_id=owner.id,
        total_amount=Decimal("10.00"),
        payment=PaymentModel(
            amount=Decimal("10.00"),
            currency="USD",
            method=PaymentMethodENUM.CARD,
            transaction_id="cs_hidden_order",
            stripe_checkout_url=CHECKOUT_URL,
            stripe_checkout_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        ),
    )
    db_session.add(order)
    await db_session.commit()

    def decode(token):
        user_id, role = {
            "checkout-owner": (owner.id, AUTHORIZED_CUSTOMER),
            "checkout-other": (other.id, AUTHORIZED_CUSTOMER),
            "checkout-manager": (owner.id, AUTHORIZED_MANAGER),
        }[token]
        return CustomerAuthorizedDTO(type="access_token", jti=token, exp=1, iat=0, sub=user_id, role=role)

    monkeypatch.setattr(dependencies, "is_valid_jwt_access_token", decode)
    app = FastAPI()
    setup_static(app)
    app.include_router(order_router, prefix="/api")
    app.include_router(order_pages_router)
    register_error_handlers(app)
    container = make_async_container(CheckoutStatusTestProvider(), context={
        AsyncConnection: db_session.bind,
        StripeCheckoutGateway: SimpleNamespace(create=stripe_create),
    })
    setup_dishka(container, app)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, order
    finally:
        await container.close()


@pytest.fixture
def stripe_create():
    return AsyncMock(return_value=None)


@pytest.mark.asyncio
async def test_checkout_returns_render_the_same_page_without_payment_information(checkout_status_client):
    client, order = checkout_status_client
    success = await client.get("/api/orders/success", params={"order_id": order.id})
    cancel = await client.get("/api/orders/cancel", params={"order_id": order.id})
    status_page = await client.get(f"/orders/{order.id}")

    for page in (success, cancel, status_page):
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert page.headers["cache-control"] == "no-store"
        assert page.text == success.text
        assert 'id="checkout-resume" rel="noreferrer" hidden' in page.text
        assert "/js/order-payment.js" in page.text
        assert CHECKOUT_URL not in page.text
        assert "успешно оплачен" not in page.text
        assert "оплата отменена" not in page.text.lower()


@pytest.mark.asyncio
async def test_checkout_status_only_exposes_the_order_to_its_customer(db_session, checkout_status_client):
    client, order = checkout_status_client
    path = f"/api/orders/{order.id}/status"

    assert (await client.get(path)).status_code == 403
    assert (await client.get(path, headers={"Authorization": "Bearer checkout-manager"})).status_code == 403
    other = await client.get(path, headers=OTHER)
    missing = await client.get(f"/api/orders/{order.id + 1}/status", headers=OWNER)
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
    assert CHECKOUT_URL not in other.text
    assert (await client.get("/api/orders/2147483648/status", headers=OWNER)).status_code == 422

    owner = await client.get(path, headers=OWNER)
    assert owner.headers["cache-control"] == "no-store"
    assert owner.json() == {
        "order_id": order.id, "status": "pending", "checkout_url": CHECKOUT_URL, "can_retry_checkout": False,
    }
    await db_session.refresh(order)
    assert order.status == OrderStatusENUM.PENDING


@pytest.mark.asyncio
async def test_status_distinguishes_waiting_payment_and_released_reservation(db_session, checkout_status_client):
    client, order = checkout_status_client
    path = f"/api/orders/{order.id}/status"
    payment = order.payment

    # Older linked Checkout Sessions do not have a persisted deadline.
    payment.stripe_checkout_expires_at = None
    await db_session.commit()
    assert (await client.get(path, headers=OWNER)).json()["checkout_url"] == CHECKOUT_URL

    payment.stripe_checkout_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db_session.commit()
    assert (await client.get(path, headers=OWNER)).json() == {
        "order_id": order.id, "status": "pending", "checkout_url": None, "can_retry_checkout": False,
    }

    reconcile = ReconcileOrderCheckout(
        SQLAlchemyTransaction(db_session),
        OrderSQLAlchemyRepository(db_session),
        BookSQLAlchemyREPO(db_session),
        CartSQLAlchemyRepository(db_session),
        PaymentJobSQLAlchemyRepository(db_session),
    )
    expired = StripeCheckout(
        session_id=payment.transaction_id,
        order_id=order.id,
        payment_id=payment.id,
        status="expired",
        payment_status="unpaid",
        amount_total=1000,
        currency="USD",
    )
    assert await reconcile.apply(expired) == ReconciliationOutcome.CANCELED
    assert (await client.get(path, headers=OWNER)).json() == {
        "order_id": order.id, "status": "session_expired", "checkout_url": None, "can_retry_checkout": False,
    }


@pytest.mark.asyncio
async def test_complete_unpaid_checkout_is_pending_without_a_resume_link(db_session, checkout_status_client):
    client, order = checkout_status_client
    payment = order.payment
    reconcile = ReconcileOrderCheckout(
        SQLAlchemyTransaction(db_session),
        OrderSQLAlchemyRepository(db_session),
        BookSQLAlchemyREPO(db_session),
        CartSQLAlchemyRepository(db_session),
        PaymentJobSQLAlchemyRepository(db_session),
    )
    completed = StripeCheckout(
        session_id=payment.transaction_id,
        order_id=order.id,
        payment_id=payment.id,
        status="complete",
        payment_status="unpaid",
        amount_total=1000,
        currency="USD",
    )

    assert await reconcile.apply(completed) == ReconciliationOutcome.UNCHANGED
    stale_open_snapshot = replace(completed, status="open", url=CHECKOUT_URL)
    assert await reconcile.apply(stale_open_snapshot) == ReconciliationOutcome.UNCHANGED

    assert (await client.get(f"/api/orders/{order.id}/status", headers=OWNER)).json() == {
        "order_id": order.id, "status": "pending", "checkout_url": None, "can_retry_checkout": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("order_status", "payment_status", "expected"), [
    (OrderStatusENUM.PAID, PaymentStatusENUM.SUCCESS, "paid"),
    (OrderStatusENUM.DELIVERED, PaymentStatusENUM.SUCCESS, "paid"),
    (OrderStatusENUM.REFUND_REQUIRED, PaymentStatusENUM.SUCCESS, "refund_required"),
    (OrderStatusENUM.CANCELED, PaymentStatusENUM.FAILED, "unavailable"),
])
async def test_terminal_status_hides_link(
    db_session, checkout_status_client, order_status, payment_status, expected,
):
    client, order = checkout_status_client
    order.status = order_status
    order.payment.status = payment_status
    await db_session.commit()

    assert (await client.get(f"/api/orders/{order.id}/status", headers=OWNER)).json() == {
        "order_id": order.id, "status": expected, "checkout_url": None, "can_retry_checkout": False,
    }


@pytest.mark.asyncio
async def test_retry_restores_session_for_the_same_order_only(db_session, checkout_status_client, stripe_create):
    client, order = checkout_status_client
    payment = order.payment
    now = datetime.now(timezone.utc)
    request_deadline = int((now + timedelta(minutes=15)).timestamp())
    payment.transaction_id = None
    payment.stripe_checkout_url = None
    payment.stripe_checkout_expires_at = None
    payment.stripe_checkout_attempt_id = "status-retry-attempt"
    payment.stripe_checkout_started_at = now
    request = {"expires_at": request_deadline}
    payment.stripe_checkout_request = request
    await db_session.commit()

    pending = {"order_id": order.id, "status": "pending", "checkout_url": None, "can_retry_checkout": True}
    assert (await client.get(f"/api/orders/{order.id}/status", headers=OWNER)).json() == pending
    path = f"/api/orders/{order.id}/checkout"
    assert (await client.post(path, headers=OTHER)).status_code == 404
    stripe_create.assert_not_awaited()

    stripe_create.side_effect = [
        None,
        StripeCheckout(
            session_id="cs_retried_order",
            order_id=order.id,
            payment_id=payment.id,
            status="open",
            payment_status="unpaid",
            amount_total=1000,
            currency="USD",
            attempt_id=payment.stripe_checkout_attempt_id,
            url=CHECKOUT_URL,
        ),
    ]
    assert (await client.post(path, headers=OWNER)).json() == pending
    restored = {**pending, "checkout_url": CHECKOUT_URL, "can_retry_checkout": False}
    assert (await client.post(path, headers=OWNER)).json() == restored
    assert (await client.post(path, headers=OWNER)).json() == restored
    assert [call.args for call in stripe_create.await_args_list] == [(payment.id, request)] * 2
    assert await db_session.scalar(select(func.count(OrderModel.id))) == 1
    await db_session.refresh(payment)
    assert payment.stripe_checkout_expires_at == datetime.fromtimestamp(request_deadline, tz=timezone.utc)
