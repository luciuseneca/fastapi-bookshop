import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import stripe
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.base import get_settings
from app.core.db.postgres import db_helper
from app.core.error_handlers import register_error_handlers
from app.order.api.requests.order.create import OrderCreateREQT, OrderItemREQT
from app.order.api.routers.order import order_router
from app.order.db.models.cart import CartItemModel, CartModel
from app.order.db.models.order import OrderItemModel, OrderModel, OrderStatusENUM, PaymentModel
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.exceptions.order import CheckoutIntentConflictERR
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.usecase.order.buy_cart import BuyCart
from app.order.usecase.order.purchase import BuyBooks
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


def buy_books(session):
    return BuyBooks(
        transaction=SQLAlchemyTransaction(session),
        book_repository=BookSQLAlchemyREPO(session),
        user_repository=CustomerSQLAlchemyREPO(session),
        order_repository=OrderSQLAlchemyRepository(session),
        stripe_checkout=StripeCheckoutGateway("sk_test_stub"),
    )


def create_order_data(book_id, quantity):
    return OrderCreateREQT(items=[OrderItemREQT(book_id=book_id, quantity=quantity)])


@pytest.mark.asyncio
async def test_cart_retry_reuses_price_quantity_and_stripe_request(db_session, monkeypatch):
    monkeypatch.setattr(get_settings().app, "catalog_currency", "EUR")
    customer, book = await add_shop(db_session)
    cart_item = CartItemModel(book_id=book.id, quantity=2)
    db_session.add(CartModel(user_id=customer.id, items=[cart_item]))
    await db_session.flush()

    create_session = AsyncMock(side_effect=[
        stripe.APIConnectionError("connection lost"),
        SimpleNamespace(id="cs_cart_retry", url="https://checkout.stripe.test/cart-retry"),
    ])
    monkeypatch.setattr(stripe.checkout.Session, "create_async", create_session)
    buy = buy_books(db_session)
    checkout = BuyCart(CartSQLAlchemyRepository(db_session), buy)

    first = await checkout.buy(customer.id, idempotency_key="cart-intent")
    assert first.order_status == OrderStatusENUM.PENDING
    assert first.stripe_checkout_url is None
    assert book.quantity == 8

    cart_item.quantity = 5
    book.price = Decimal("29.99")
    book.discount_percent = 0
    await db_session.flush()
    replay = await checkout.buy(customer.id, idempotency_key="cart-intent")
    assert (replay.order_id, replay.payment_id) == (first.order_id, first.payment_id)
    assert replay.stripe_checkout_url == "https://checkout.stripe.test/cart-retry"
    assert await checkout.buy(customer.id, idempotency_key="cart-intent") == replay
    assert create_session.call_count == 2
    assert create_session.call_args_list[0] == create_session.call_args_list[1]
    request = create_session.call_args.kwargs
    assert request["adaptive_pricing"] == {"enabled": False}
    assert request["line_items"] == [{
        "price_data": {
            "currency": "eur", "unit_amount": 1499, "product_data": {"name": book.title},
        },
        "quantity": 2,
    }]

    order = await db_session.get(OrderModel, first.order_id)
    payment = await db_session.get(PaymentModel, first.payment_id)
    line = await db_session.scalar(select(OrderItemModel).where(OrderItemModel.order_id == order.id))
    assert (line.quantity, line.price) == (2, Decimal("14.99"))
    assert order.total_amount == payment.amount == Decimal("29.98")
    assert payment.currency == "EUR"
    assert book.quantity == 8

    with pytest.raises(CheckoutIntentConflictERR):
        await buy.buy(customer.id, create_order_data(book.id, 2), idempotency_key="cart-intent")


@pytest.mark.asyncio
async def test_checkout_http_requires_a_key_and_returns_the_original_order(db_session, monkeypatch):
    customer, book = await add_shop(db_session)
    create = AsyncMock(return_value=SimpleNamespace(
        id="cs_http_checkout", url="https://checkout.stripe.test/http-checkout",
    ))
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)
    app = FastAPI()
    app.include_router(order_router)
    register_error_handlers(app)
    app.dependency_overrides[auth_customer] = lambda: SimpleNamespace(sub=customer.id)
    app.dependency_overrides[db_helper.session_getter] = lambda: db_session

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


@pytest.mark.asyncio
async def test_parallel_retries_make_one_order_and_allow_a_new_intent(engine, setup_db, monkeypatch):
    def create_session(idempotency_key, **kwargs):
        return SimpleNamespace(
            id=f"cs_{idempotency_key}",
            url=f"https://checkout.stripe.test/{idempotency_key}",
        )

    create = AsyncMock(side_effect=create_session)
    monkeypatch.setattr(stripe.checkout.Session, "create_async", create)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        customer, book = await add_shop(session)
        customer_id, book_id = customer.id, book.id
        author_id, category_id = book.author_id, book.category_id
        await session.commit()

    start = asyncio.Barrier(2)
    order_data = create_order_data(book_id, 2)

    async def checkout():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await start.wait()
            return await buy_books(session).buy(customer_id, order_data, idempotency_key="same")

    try:
        first, replay = await asyncio.wait_for(asyncio.gather(checkout(), checkout()), timeout=5)
        assert first == replay
        assert {call.kwargs["idempotency_key"] for call in create.call_args_list} == {
            f"bookshop_checkout_{first.payment_id}",
        }

        async with AsyncSession(engine, expire_on_commit=False) as session:
            buy = buy_books(session)
            with pytest.raises(CheckoutIntentConflictERR):
                await buy.buy(customer_id, create_order_data(book_id, 3), idempotency_key="same")

            second = await buy.buy(customer_id, order_data, idempotency_key="new-intent")
            assert second.order_id != first.order_id
            orders = await session.scalars(select(OrderModel.id).where(OrderModel.user_id == customer_id))
            assert set(orders) == {first.order_id, second.order_id}
            assert (await session.get(BookModel, book_id)).quantity == 6
    finally:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(delete(UserModel).where(UserModel.id == customer_id))
            await session.execute(delete(BookModel).where(BookModel.id == book_id))
            await session.execute(delete(BookCategoryModel).where(BookCategoryModel.id == category_id))
            await session.execute(delete(AuthorModel).where(AuthorModel.id == author_id))
