import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.postgres import db_helper
from app.order.api.routers import cart as cart_api
from app.order.db.models.cart import CartItemModel, CartModel
from app.order.db.sqlalchemy.repositories.cart import CartItemSQLAlchemyRepository, CartSQLAlchemyRepository
from app.user.api.dependencies import auth_customer
from tests.integration.order.test_checkout_intent import committed_shop


@pytest.mark.asyncio
async def test_payment_cleanup_preserves_cart_line_being_edited(engine, committed_shop):
    user_id, book_id = committed_shop
    async with AsyncSession(engine) as editor, AsyncSession(engine) as worker:
        async with editor.begin():
            cart = CartModel(user_id=user_id, items=[CartItemModel(book_id=book_id, quantity=1)])
            editor.add(cart)
            await editor.flush()
            cart_id = cart.id

        worker_carts = CartSQLAlchemyRepository(worker)
        async with worker.begin():
            line, = await worker_carts.get_checkout_items(user_id)
            snapshot = [(line.source_cart_item_id, line.source_cart_item_version, line.book_id, line.quantity)]

        async with editor.begin():
            editor_items = CartItemSQLAlchemyRepository(editor)
            item = await editor_items.get_by_cart_and_book_id(cart_id, book_id)

            # The worker must wait for the edit that has read the line and is about to update it.
            with pytest.raises(DBAPIError) as err:
                async with worker.begin():
                    await worker.execute(text("SET LOCAL lock_timeout = '100ms'"))
                    await worker_carts.remove_unchanged_items(user_id, snapshot)
            assert err.value.orig.sqlstate == "55P03"
            item.quantity += 1

        async with worker.begin():
            await worker_carts.remove_unchanged_items(user_id, snapshot)
            quantity = await worker.scalar(select(CartItemModel.quantity).where(
                CartItemModel.cart_id == cart_id, CartItemModel.book_id == book_id,
            ))
        assert quantity == 2


@pytest.mark.asyncio
async def test_parallel_cart_adds_create_one_cart_and_do_not_lose_units(engine, committed_shop, monkeypatch):
    user_id, book_id = committed_shop
    app = FastAPI()
    app.include_router(cart_api.cart_router)
    app.dependency_overrides[auth_customer] = lambda: SimpleNamespace(sub=user_id)
    monkeypatch.setattr(cart_api, "publish_customer_personal_books_reco_rmq_safe", AsyncMock())

    async def get_session():
        async with AsyncSession(engine) as session:
            yield session

    app.dependency_overrides[db_helper.session_getter] = get_session

    async def checkout_line():
        async with AsyncSession(engine) as session:
            line, = await CartSQLAlchemyRepository(session).get_checkout_items(user_id)
        return line

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for expected in (4, 8):
            start = asyncio.Barrier(4)

            async def add():
                await start.wait()
                return await client.post("/cart", params={"book_id": book_id})

            responses = await asyncio.wait_for(asyncio.gather(*(add() for _ in range(4))), timeout=10)
            assert all(response.status_code == 201 for response in responses)
            line = await checkout_line()
            assert (line.book_id, line.quantity) == (book_id, expected)

        response = await client.patch(f"/cart/{book_id}/quantity", params={"quantity": 3})
        assert response.status_code == 200 and response.json()["quantity"] == 3
        edited = await checkout_line()
        assert edited.source_cart_item_id == line.source_cart_item_id
        assert edited.source_cart_item_version != line.source_cart_item_version
        response = await client.patch(f"/cart/{book_id}/quantity", params={"quantity": 3})
        assert response.status_code == 200
        assert await checkout_line() == edited
        response = await client.patch(f"/cart/{book_id}/quantity", params={"quantity": 0})
        assert response.status_code == 200 and response.json() == {"quantity": 0}
