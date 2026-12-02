import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.order.db.models.cart import CartItemModel, CartModel
from app.order.db.sqlalchemy.repositories.cart import CartItemSQLAlchemyRepository, CartSQLAlchemyRepository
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
            snapshot = await worker_carts.snapshot_purchased_items(user_id, [book_id])

        async with editor.begin():
            editor_items = CartItemSQLAlchemyRepository(editor)
            item = await editor_items.get_by_cart_and_book_id(cart_id, book_id)

            # The worker must wait for the edit that has read the line and is about to update it.
            with pytest.raises(DBAPIError) as err:
                async with worker.begin():
                    await worker.execute(text("SET LOCAL lock_timeout = '100ms'"))
                    await worker_carts.remove_unchanged_items(snapshot)
            assert err.value.orig.sqlstate == "55P03"
            item.quantity += 1

        async with worker.begin():
            await worker_carts.remove_unchanged_items(snapshot)
            quantity = await worker.scalar(select(CartItemModel.quantity).where(
                CartItemModel.cart_id == cart_id, CartItemModel.book_id == book_id,
            ))
        assert quantity == 2
