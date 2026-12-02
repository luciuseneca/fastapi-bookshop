import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.base import get_settings
from app.order.db.models.order import OrderItemModel, OrderModel, OrderStatusENUM, PaymentModel
from app.order.exceptions.order import CheckoutReservationLimitERR, OrderAmountOutOfRangeERR
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.product.db.postgres.models import BookModel
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM
from app.user.exception.customer.not_active import CustomerNotActiveERR
from app.user.exception.jwt.forbidden import JwtRoleForbiddenERR
from tests.integration.order.test_checkout_intent import (
    add_shop,
    buy_books,
    committed_shop,
    create_order_data,
    stripe_session,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changed_fields", "expected_error"),
    [
        ({"status": UserStatusENUM.DISABLED}, CustomerNotActiveERR),
        ({"status": UserStatusENUM.PENDING_VERIFICATION}, CustomerNotActiveERR),
        ({"role": UserRoleENUM.MANAGER}, JwtRoleForbiddenERR),
    ],
)
async def test_new_checkout_uses_current_account_even_if_cached(
    engine, committed_shop, monkeypatch, changed_fields, expected_error,
):
    customer_id, book_id = committed_shop
    create = AsyncMock(side_effect=lambda request, **_: stripe_session(
        request, session_id="cs_auth_checkout", url="https://checkout.stripe.test/auth-checkout",
    ))
    monkeypatch.setattr(stripe.checkout.SessionService, "create_async", create)

    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            cached_user = await session.get(UserModel, customer_id)
        checkout = buy_books(session)
        data = create_order_data(book_id, 2)
        original = await checkout.buy(customer_id, data, idempotency_key="original")
        async with AsyncSession(engine) as admin, admin.begin():
            user = await admin.get(UserModel, customer_id)
            for name, value in changed_fields.items():
                setattr(user, name, value)

        assert cached_user.status == UserStatusENUM.ACTIVE
        assert cached_user.role == UserRoleENUM.CUSTOMER
        cart_loader = AsyncMock(return_value=data)
        with pytest.raises(expected_error) as err:
            await checkout.buy(customer_id, idempotency_key="new", load_cart_items=cart_loader)
        assert err.value.code == 403
        cart_loader.assert_not_awaited()

        assert await checkout.buy(customer_id, data, idempotency_key="original") == original
        assert (await session.get(BookModel, book_id)).quantity == 8
        orders = await session.scalars(select(OrderModel.id).where(OrderModel.user_id == customer_id))
        assert list(orders) == [original.order_id]
        create.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("order_limit", "unit_limit"), [(1, 10), (10, 3)])
async def test_simultaneous_intents_share_reservation_limit(
    engine, committed_shop, monkeypatch, order_limit, unit_limit,
):
    customer_id, book_id = committed_shop
    limits = get_settings().order
    monkeypatch.setattr(limits, "max_active_checkout_orders", order_limit)
    monkeypatch.setattr(limits, "max_active_checkout_units", unit_limit)
    create = AsyncMock(return_value=None)
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)

    async def place_order(key):
        async with AsyncSession(engine, expire_on_commit=False) as session:
            return await buy_books(session).buy(
                customer_id, create_order_data(book_id, 2), idempotency_key=key,
            )

    results = await asyncio.wait_for(
        asyncio.gather(place_order("first"), place_order("second"), return_exceptions=True),
        timeout=5,
    )

    assert sum(isinstance(result, CheckoutReservationLimitERR) for result in results) == 1
    assert sum(not isinstance(result, BaseException) for result in results) == 1
    create.assert_awaited_once()
    async with AsyncSession(engine) as session:
        assert (await session.get(BookModel, book_id)).quantity == 8


@pytest.mark.asyncio
async def test_pending_order_with_multiple_lines_counts_as_one_reservation(db_session, monkeypatch):
    customer, book = await add_shop(db_session)
    limits = get_settings().order
    monkeypatch.setattr(limits, "max_active_checkout_orders", 2)
    monkeypatch.setattr(limits, "max_active_checkout_units", 4)
    monkeypatch.setattr(StripeCheckoutGateway, "create", AsyncMock(return_value=None))

    second_book = BookModel(
        slug="second-checkout-book", title="Second checkout book", quantity=10,
        price=Decimal("10.00"), author_id=book.author_id, category_id=book.category_id,
    )
    db_session.add(second_book)
    await db_session.flush()

    for status in (OrderStatusENUM.PENDING, OrderStatusENUM.PAID, OrderStatusENUM.CANCELED):
        db_session.add(OrderModel(
            user_id=customer.id, status=status, total_amount=Decimal("20.00"),
            items=[
                OrderItemModel(book_id=book.id, quantity=1, price=Decimal("10.00")),
                OrderItemModel(book_id=second_book.id, quantity=1, price=Decimal("10.00")),
            ],
        ))
    await db_session.commit()
    result = await buy_books(db_session).buy(
        customer.id, create_order_data(book.id, 2), idempotency_key="fits-limits",
    )
    assert result.order_status == OrderStatusENUM.PENDING
    assert book.quantity == 8


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("price", "quantity", "total"),
    [(Decimal("50000000.00"), 2, None), (Decimal("99999999.99"), 1, Decimal("99999999.99"))],
)
async def test_checkout_validates_numeric_limit_before_flushing_order(
    db_session, monkeypatch, price, quantity, total,
):
    customer, book = await add_shop(db_session)
    customer_id, book_id = customer.id, book.id
    book.price = price
    book.discount_percent = 0
    await db_session.commit()
    create = AsyncMock(return_value=None)
    monkeypatch.setattr(StripeCheckoutGateway, "create", create)
    checkout = buy_books(db_session)

    if total is None:
        with pytest.raises(OrderAmountOutOfRangeERR):
            await checkout.buy(customer_id, create_order_data(book_id, quantity), idempotency_key="price")
        assert await db_session.scalar(select(OrderModel.id).where(OrderModel.user_id == customer_id)) is None
        assert (await db_session.get(BookModel, book_id)).quantity == 10
        create.assert_not_awaited()
    else:
        result = await checkout.buy(customer_id, create_order_data(book_id, quantity), idempotency_key="price")
        assert (await db_session.get(OrderModel, result.order_id)).total_amount == total
        assert (await db_session.get(PaymentModel, result.payment_id)).amount == total
