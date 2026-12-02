import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import stripe
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.base import get_settings
from app.core.error_handlers import register_error_handlers
from app.order.api.requests.order.create import OrderCreateREQT, OrderItemREQT
from app.order.api.routers.order import order_router
from app.order.db.models.cart import CartItemModel, CartModel
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
)
from app.order.db.models.payment_job import PaymentJobModel
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.exceptions.order import CheckoutIntentConflictERR, OrderBookNotAvailableERR
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway, StripeCheckoutRejected
from app.order.usecase.order.buy_cart import BuyCart
from app.order.usecase.order.create_checkout import CreateOrderCheckout
from app.order.usecase.order.purchase import BuyBooks
from app.order.usecase.order.reconcile import ReconcileOrderCheckout, ReconciliationOutcome
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api.dependencies import auth_customer
from app.user.db.postgres.models import UserModel
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO


async def add_shop(session):
    customer = UserModel(username="checkout-reader", email="checkout-reader@example.test")
    book = BookModel(
        slug="checkout-book", title="Checkout book", quantity=10,
        price=Decimal("19.99"), discount_percent=25,
        author=AuthorModel(slug="checkout-author", name="Checkout author"),
        category=BookCategoryModel(slug="checkout-category", title="Checkout category"),
    )
    session.add_all([customer, book])
    await session.flush()
    return customer, book


@pytest_asyncio.fixture
async def committed_shop(engine, setup_db):
    async with AsyncSession(engine, expire_on_commit=False) as session:
        customer, book = await add_shop(session)
        customer_id, book_id = customer.id, book.id
        author_id, category_id = book.author_id, book.category_id
        await session.commit()

    try:
        yield customer_id, book_id
    finally:
        async with AsyncSession(engine) as session, session.begin():
            await delete_test_orders(session, customer_id)
            await session.execute(delete(UserModel).where(UserModel.id == customer_id))
            await session.execute(delete(BookModel).where(BookModel.id == book_id))
            await session.execute(delete(BookCategoryModel).where(BookCategoryModel.id == category_id))
            await session.execute(delete(AuthorModel).where(AuthorModel.id == author_id))


async def delete_test_orders(session, user_id):
    order_ids = select(OrderModel.id).where(OrderModel.user_id == user_id)
    for model in (PaymentJobModel, PaymentModel, OrderItemModel):
        await session.execute(delete(model).where(model.order_id.in_(order_ids)))
    await session.execute(delete(OrderModel).where(OrderModel.user_id == user_id))


def buy_books(session):
    transaction = SQLAlchemyTransaction(session)
    books = BookSQLAlchemyREPO(session)
    orders = OrderSQLAlchemyRepository(session)
    return BuyBooks(
        transaction=transaction,
        book_repository=books,
        user_repository=CustomerSQLAlchemyREPO(session),
        order_repository=orders,
        create_checkout=CreateOrderCheckout(transaction, orders, books, StripeCheckoutGateway("sk_test_stub")),
    )


def create_order_data(book_id, quantity):
    return OrderCreateREQT(items=[OrderItemREQT(book_id=book_id, quantity=quantity)])


def stripe_session(request, *, session_id, url, expires_at=None):
    return SimpleNamespace(to_dict=lambda: {
        "object": "checkout.session", "id": session_id, "url": url,
        "mode": request["mode"], "metadata": request["metadata"],
        "status": "open", "payment_status": "unpaid",
        "amount_total": sum(line["price_data"]["unit_amount"] * line["quantity"] for line in request["line_items"]),
        "currency": request["line_items"][0]["price_data"]["currency"],
        "expires_at": request["expires_at"] if expires_at is None else expires_at,
    })


@pytest.mark.asyncio
async def test_cart_retry_reuses_price_quantity_and_stripe_request(db_session, monkeypatch):
    monkeypatch.setattr(get_settings().app, "catalog_currency", "EUR")
    monkeypatch.setattr(get_settings().stripe, "checkout_ttl_minutes", 30)
    customer, book = await add_shop(db_session)
    cart_item = CartItemModel(book_id=book.id, quantity=2)
    db_session.add(CartModel(user_id=customer.id, items=[cart_item]))
    await db_session.commit()
    initial_version = cart_item.version

    async def create_after_timeout(request, *, options):
        assert not db_session.in_transaction()
        if create_session.await_count == 1:
            raise stripe.APIConnectionError("connection lost")
        return stripe_session(
            request, session_id="cs_cart_retry", url="https://checkout.stripe.test/cart-retry",
            expires_at=request["expires_at"] - 60,
        )

    create_session = AsyncMock(side_effect=create_after_timeout)
    monkeypatch.setattr(stripe.checkout.SessionService, "create_async", create_session)
    buy = buy_books(db_session)
    checkout = BuyCart(CartSQLAlchemyRepository(db_session), buy)

    first = await checkout.buy(customer.id, idempotency_key="cart-intent")
    assert first.order_status == OrderStatusENUM.PENDING
    assert first.stripe_checkout_url is None
    assert book.quantity == 8

    cart_item.quantity = 5
    book.price = Decimal("29.99")
    book.discount_percent = 0
    monkeypatch.setattr(get_settings().stripe, "checkout_ttl_minutes", 60)
    await db_session.commit()
    replay = await checkout.buy(customer.id, idempotency_key="cart-intent")
    assert (replay.order_id, replay.payment_id) == (first.order_id, first.payment_id)
    assert replay.stripe_checkout_url == "https://checkout.stripe.test/cart-retry"
    assert await checkout.buy(customer.id, idempotency_key="cart-intent") == replay
    assert create_session.call_count == 2
    assert create_session.call_args_list[0] == create_session.call_args_list[1]
    request = create_session.await_args.args[0]
    assert request["adaptive_pricing"] == {"enabled": False}
    assert request["line_items"] == [{
        "price_data": {
            "currency": "eur", "unit_amount": 1499, "product_data": {"name": book.title},
        },
        "quantity": 2,
    }]

    async with db_session.begin():
        order = await db_session.get(OrderModel, first.order_id)
        payment = await db_session.get(PaymentModel, first.payment_id)
        line = await db_session.scalar(select(OrderItemModel).where(OrderItemModel.order_id == order.id))
    assert (line.quantity, line.price) == (2, Decimal("14.99"))
    assert (line.source_cart_item_id, line.source_cart_item_version) == (cart_item.id, initial_version)
    assert order.total_amount == payment.amount == Decimal("29.98")
    assert payment.currency == "EUR"
    assert payment.stripe_checkout_attempt_id == request["metadata"]["checkout_attempt_id"]
    assert payment.stripe_checkout_expires_at == datetime.fromtimestamp(request["expires_at"] - 60, timezone.utc)
    assert payment.stripe_checkout_request is None
    assert book.quantity == 8

    with pytest.raises(CheckoutIntentConflictERR):
        await buy.buy(customer.id, create_order_data(book.id, 2), idempotency_key="cart-intent")


@pytest.mark.asyncio
async def test_cart_checkout_refuses_to_commit_caller_transaction(db_session, monkeypatch):
    customer, book = await add_shop(db_session)
    customer_id, book_id = customer.id, book.id
    db_session.add(CartModel(user_id=customer_id, items=[CartItemModel(book_id=book_id, quantity=2)]))
    await db_session.commit()
    create = AsyncMock()
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)
    checkout = BuyCart(CartSQLAlchemyRepository(db_session), buy_books(db_session))

    async with db_session.begin() as caller_transaction:
        book.quantity = 9
        await db_session.flush()
        with pytest.raises(InvalidRequestError):
            await checkout.buy(customer_id, idempotency_key="caller-transaction")
        assert caller_transaction.is_active
        await caller_transaction.rollback()

    assert (await db_session.get(BookModel, book_id)).quantity == 10
    assert await db_session.scalar(select(OrderModel.id).where(OrderModel.user_id == customer_id)) is None
    create.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("first_response_lost", [False, True])
async def test_checkout_releases_reservation_only_after_definitive_first_rejection(
    db_session, monkeypatch, first_response_lost,
):
    customer, book = await add_shop(db_session)
    await db_session.commit()
    rejection = stripe.InvalidRequestError("invalid request", param="line_items", http_status=400)
    responses = [stripe.APIConnectionError("connection lost")] if first_response_lost else []
    create = AsyncMock(side_effect=[*responses, rejection])
    monkeypatch.setattr(stripe.checkout.SessionService, "create_async", create)
    buy = buy_books(db_session)
    order_data = create_order_data(book.id, 2)

    first = await buy.buy(customer.id, order_data, idempotency_key="rejection")
    retry = await buy.buy(customer.id, order_data, idempotency_key="rejection")
    assert first == retry
    payment = await db_session.get(PaymentModel, first.payment_id)
    if first_response_lost:
        assert retry.order_status == OrderStatusENUM.PENDING
        assert payment.stripe_checkout_rejected_at is None
        assert book.quantity == 8
        assert create.await_args_list[0] == create.await_args_list[1]
    else:
        assert retry.order_status == OrderStatusENUM.CANCELED
        assert retry.payment_status == PaymentStatusENUM.FAILED
        assert payment.stripe_checkout_rejected_at is not None
        assert book.quantity == 10
        create.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("previously_dispatched", [False, True])
async def test_checkout_dispatch_window_only_releases_never_sent_reservation(
    db_session, monkeypatch, previously_dispatched,
):
    customer, book = await add_shop(db_session)
    now = datetime.now(timezone.utc)
    book.quantity -= 2
    payment = PaymentModel(
        amount=Decimal("20.00"), currency="USD", method=PaymentMethodENUM.CARD,
        stripe_checkout_attempt_id="expiry-window-attempt",
        stripe_checkout_started_at=now - timedelta(minutes=1) if previously_dispatched else None,
        stripe_checkout_request={"expires_at": int((now + timedelta(minutes=29)).timestamp())},
    )
    order = OrderModel(
        user_id=customer.id, total_amount=payment.amount, payment=payment,
        items=[OrderItemModel(book_id=book.id, quantity=2, price=Decimal("10.00"))],
    )
    db_session.add(order)
    await db_session.commit()
    create = AsyncMock(side_effect=StripeCheckoutRejected)
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)
    repo = OrderSQLAlchemyRepository(db_session)
    gateway = StripeCheckoutGateway("sk_test_stub")
    checkout = CreateOrderCheckout(
        SQLAlchemyTransaction(db_session), repo, BookSQLAlchemyREPO(db_session), gateway,
    )

    try:
        result = await checkout.create(order.id)
    finally:
        await gateway.close()

    if previously_dispatched:
        assert result.order_status == OrderStatusENUM.PENDING
        assert book.quantity == 8
        create.assert_awaited_once()
    else:
        assert result.order_status == OrderStatusENUM.CANCELED
        assert book.quantity == 10
        create.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_worker_can_resume_after_request_wait_budget(db_session, monkeypatch):
    from app.order.service.infrastructure import stripe_checkout

    customer, book = await add_shop(db_session)
    await db_session.commit()
    gateway = StripeCheckoutGateway("sk_test_stub")
    monkeypatch.setattr(stripe_checkout, "STRIPE_WAIT_SECONDS", 0.02)
    wait_forever = asyncio.Event()

    async def create_after_budget(request, *, options):
        if create.await_count == 1:
            await wait_forever.wait()
        return stripe_session(request, session_id="cs_retry_worker", url="https://checkout.stripe.test/recovered")

    create = AsyncMock(side_effect=create_after_budget)
    monkeypatch.setattr(stripe.checkout.SessionService, "create_async", create)
    buy = buy_books(db_session)
    order_data = create_order_data(book.id, 2)
    first = await buy.buy(customer.id, order_data, idempotency_key="recovery")
    assert first.order_status == OrderStatusENUM.PENDING
    assert first.stripe_checkout_url is None

    repo = OrderSQLAlchemyRepository(db_session)
    now = datetime.now(timezone.utc) + timedelta(seconds=30)
    async with db_session.begin():
        assert first.order_id in await repo.get_checkout_retry_ids(now, after_id=0)
    worker = CreateOrderCheckout(
        SQLAlchemyTransaction(db_session), repo, BookSQLAlchemyREPO(db_session), gateway,
    )
    try:
        recovered = await worker.create(first.order_id)
    finally:
        await gateway.close()
    assert recovered.stripe_checkout_url == "https://checkout.stripe.test/recovered"
    assert await buy.buy(customer.id, order_data, idempotency_key="recovery") == recovered
    assert create.await_args_list[0] == create.await_args_list[1]
    assert book.quantity == 8


@pytest.mark.asyncio
async def test_definitive_rejection_survives_stock_lock(engine, committed_shop, monkeypatch):
    from app.order.usecase.order import create_checkout

    customer_id, book_id = committed_shop
    monkeypatch.setattr(create_checkout, "CHECKOUT_SAVE_SECONDS", 0.1)

    async with AsyncSession(engine) as locker, AsyncSession(engine, expire_on_commit=False) as session:
        async def reject_checkout(*args):
            await locker.execute(select(BookModel.id).where(BookModel.id == book_id).with_for_update())
            raise StripeCheckoutRejected

        create = AsyncMock(side_effect=reject_checkout)
        monkeypatch.setattr(StripeCheckoutGateway, "create", create)
        buy = buy_books(session)
        order_data = create_order_data(book_id, 2)
        pending = await buy.buy(customer_id, order_data, idempotency_key="reject-locked-stock")
        assert pending.order_status == OrderStatusENUM.PENDING

        async with AsyncSession(engine) as observer:
            payment = await observer.get(PaymentModel, pending.payment_id)
            assert payment.stripe_checkout_rejected_at is not None
            assert (await observer.get(BookModel, book_id)).quantity == 8

        await locker.rollback()
        canceled = await buy.buy(customer_id, order_data, idempotency_key="reject-locked-stock")
        assert canceled.order_id == pending.order_id
        assert canceled.order_status == OrderStatusENUM.CANCELED
        assert (await session.get(BookModel, book_id)).quantity == 10
        create.assert_awaited_once()


@pytest.mark.asyncio
async def test_checkout_http_requires_a_key_and_returns_the_original_order(db_session, monkeypatch):
    customer, book = await add_shop(db_session)
    await db_session.commit()
    create = AsyncMock(side_effect=lambda request, **_: stripe_session(
        request, session_id="cs_http_checkout", url="https://checkout.stripe.test/http-checkout",
    ))
    monkeypatch.setattr(stripe.checkout.SessionService, "create_async", create)
    purchase = buy_books(db_session)

    class CheckoutTestProvider(Provider):
        books = from_context(BuyBooks, scope=Scope.APP)
        cart = from_context(BuyCart, scope=Scope.APP)

    container = make_async_container(CheckoutTestProvider(), context={
        BuyBooks: purchase,
        BuyCart: BuyCart(CartSQLAlchemyRepository(db_session), purchase),
    })
    app = FastAPI()
    app.include_router(order_router)
    register_error_handlers(app)
    app.dependency_overrides[auth_customer] = lambda: SimpleNamespace(sub=customer.id)
    setup_dishka(container, app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = {"items": [{"book_id": book.id, "quantity": 1}]}
        assert (await client.post("/orders", json=body)).status_code == 422
        assert (await client.post("/orders/from-cart")).status_code == 422

        headers = {"Idempotency-Key": "http-checkout"}
        first = await client.post("/orders", json=body, headers=headers)
        replay = await client.post("/orders", json=body, headers=headers)
        assert first.status_code == replay.status_code == 201
        assert first.json() == replay.json()
        assert first.json()["checkout_url"] == "https://checkout.stripe.test/http-checkout"
        assert first.json()["order_status"] == first.json()["payment_status"] == "pending"

        conflict = await client.post("/orders/from-cart", headers=headers)
        assert conflict.status_code == 409
        assert conflict.json()["error_code"] == "checkout_idempotency_conflict"
        create.assert_awaited_once()
    await container.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("quantity, is_available", [(4, True), (1, True), (4, False)])
async def test_cart_checkout_uses_book_state_at_lock(engine, committed_shop, monkeypatch, quantity, is_available):
    customer_id, book_id = committed_shop
    create = AsyncMock(return_value=None)
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)

    async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as session:
        session.add(CartModel(user_id=customer_id, items=[CartItemModel(book_id=book_id, quantity=2)]))
        await session.commit()
        async with session.begin():
            cached_book = await session.get(BookModel, book_id)

        async with AsyncSession(engine) as concurrent_session, concurrent_session.begin():
            book = await concurrent_session.get(BookModel, book_id)
            book.quantity = quantity
            book.is_available = is_available
            book.price = Decimal("25.00")
            book.discount_percent = 20

        assert cached_book.quantity == 10
        checkout = BuyCart(CartSQLAlchemyRepository(session), buy_books(session))
        if quantity >= 2 and is_available:
            result = await checkout.buy(customer_id, idempotency_key="cart-fresh-stock")
            order = await session.get(OrderModel, result.order_id)
            assert order.total_amount == Decimal("40.00")
            assert create.await_args.args[1]["line_items"][0]["price_data"]["unit_amount"] == 2000
            quantity -= 2
        else:
            with pytest.raises(OrderBookNotAvailableERR):
                await checkout.buy(customer_id, idempotency_key="cart-fresh-stock")
            assert await session.scalar(select(OrderModel.id).where(OrderModel.user_id == customer_id)) is None
            create.assert_not_awaited()

    async with AsyncSession(engine) as session:
        assert (await session.get(BookModel, book_id)).quantity == quantity


@pytest.mark.asyncio
async def test_expired_checkout_restores_stock_after_concurrent_commit(engine, committed_shop, monkeypatch):
    customer_id, book_id = committed_shop
    monkeypatch.setattr(StripeCheckoutGateway, "create", AsyncMock(return_value=None))

    async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as session:
        order = await buy_books(session).buy(
            customer_id, create_order_data(book_id, 2), idempotency_key="expired-stock",
        )
        async with session.begin():
            cached_book = await session.get(BookModel, book_id)
            payment = await session.get(PaymentModel, order.payment_id)
        checkout = StripeCheckout(
            session_id="cs_expired_stock", order_id=order.order_id, payment_id=payment.id,
            status="expired", payment_status="unpaid", amount_total=2998, currency=payment.currency,
            attempt_id=payment.stripe_checkout_attempt_id,
        )

        async with AsyncSession(engine) as concurrent_session, concurrent_session.begin():
            book = await concurrent_session.get(BookModel, book_id)
            book.quantity -= 3

        assert cached_book.quantity == 8
        reconcile = ReconcileOrderCheckout(
            transaction=SQLAlchemyTransaction(session),
            order_repository=OrderSQLAlchemyRepository(session),
            book_repository=BookSQLAlchemyREPO(session),
            payment_jobs=PaymentJobSQLAlchemyRepository(session),
        )
        assert await reconcile.apply(checkout) == ReconciliationOutcome.CANCELED
        assert await reconcile.apply(checkout) == ReconciliationOutcome.UNCHANGED
        assert payment.status == PaymentStatusENUM.FAILED

    async with AsyncSession(engine) as session:
        assert (await session.get(BookModel, book_id)).quantity == 7


@pytest.mark.asyncio
async def test_parallel_retries_make_one_order_and_allow_a_new_intent(engine, committed_shop, monkeypatch):
    def create_session(request, *, options):
        idempotency_key = options["idempotency_key"]
        return stripe_session(
            request,
            session_id=f"cs_{idempotency_key}",
            url=f"https://checkout.stripe.test/{idempotency_key}",
        )

    create = AsyncMock(side_effect=create_session)
    monkeypatch.setattr(stripe.checkout.SessionService, "create_async", create)
    customer_id, book_id = committed_shop
    start = asyncio.Barrier(2)
    order_data = create_order_data(book_id, 2)

    async def checkout():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await start.wait()
            return await buy_books(session).buy(customer_id, order_data, idempotency_key="same")

    first, replay = await asyncio.wait_for(asyncio.gather(checkout(), checkout()), timeout=5)
    assert first == replay
    assert len({call.kwargs["options"]["idempotency_key"] for call in create.await_args_list}) == 1

    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            payment = await session.get(PaymentModel, first.payment_id)
        assert create.await_args.kwargs["options"]["idempotency_key"] == (
            f"bookshop_checkout_{payment.stripe_checkout_attempt_id}"
        )
        buy = buy_books(session)
        with pytest.raises(CheckoutIntentConflictERR):
            await buy.buy(customer_id, create_order_data(book_id, 3), idempotency_key="same")

        second = await buy.buy(customer_id, order_data, idempotency_key="new-intent")
        assert second.order_id != first.order_id
        orders = await session.scalars(select(OrderModel.id).where(OrderModel.user_id == customer_id))
        assert set(orders) == {first.order_id, second.order_id}
        assert (await session.get(BookModel, book_id)).quantity == 6
