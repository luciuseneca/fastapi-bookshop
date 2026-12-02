from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from app.order.db.models.cart import CartItemModel, CartModel
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
)
from app.order.db.models.payment_job import PaymentJobKind, PaymentJobModel
from app.user.db.postgres.models import UserModel
from tests.integration.order.test_checkout_intent import add_shop


@pytest_asyncio.fixture
async def financial_rows(db_session):
    user, book = await add_shop(db_session)
    item = OrderItemModel(book_id=book.id, quantity=1, price=book.price)
    order = OrderModel(user_id=user.id, total_amount=book.price, status=OrderStatusENUM.PAID, items=[item])
    payment = PaymentModel(
        order=order, amount=book.price, status=PaymentStatusENUM.SUCCESS, method=PaymentMethodENUM.CARD,
        transaction_id="cs_financial_constraints",
    )
    cart_item = CartItemModel(book_id=book.id, quantity=1)
    db_session.add_all([payment, CartModel(user_id=user.id, items=[cart_item])])
    await db_session.flush()
    db_session.add(PaymentJobModel(order_id=order.id, kind=PaymentJobKind.RECOMMENDATIONS))
    await db_session.flush()
    return {
        UserModel: user.id,
        OrderModel: order.id,
        OrderItemModel: item.id,
        PaymentModel: payment.id,
        CartItemModel: cart_item.id,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "column", "value", "constraint"),
    [
        (OrderModel, "total_amount", Decimal("-0.01"), "ck_orders_total_amount_nonnegative"),
        (OrderModel, "total_amount", Decimal("NaN"), "ck_orders_total_amount_nonnegative"),
        (PaymentModel, "amount", Decimal("-0.01"), "ck_payments_amount_nonnegative"),
        (PaymentModel, "amount", Decimal("NaN"), "ck_payments_amount_nonnegative"),
        (OrderItemModel, "price", Decimal("-0.01"), "ck_order_items_price_nonnegative"),
        (OrderItemModel, "price", Decimal("NaN"), "ck_order_items_price_nonnegative"),
        (OrderItemModel, "quantity", 0, "ck_order_items_quantity_positive"),
        (CartItemModel, "quantity", 0, "ck_cart_items_quantity_positive"),
    ],
)
async def test_invalid_financial_values_are_rejected(db_session, financial_rows, model, column, value, constraint):
    table = model.__table__
    statement = update(table).where(table.c.id == financial_rows[model]).values({column: value})

    with pytest.raises(IntegrityError, match=constraint) as error:
        async with db_session.begin_nested():
            await db_session.execute(statement)

    assert error.value.orig.sqlstate == "23514"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parent", "child", "constraint"),
    [
        (UserModel, OrderModel, "fk_orders_user_id_users"),
        (OrderModel, OrderItemModel, "fk_order_items_order_id_orders"),
        (OrderModel, PaymentModel, "fk_payments_order_id_orders"),
        (OrderModel, PaymentJobModel, "fk_order_payment_jobs_order_id_orders"),
    ],
)
async def test_financial_history_cannot_be_deleted_through_parent(db_session, financial_rows, parent, child, constraint):
    # Isolate each order FK so an unrelated restriction cannot make the test pass.
    if parent is OrderModel:
        for dependent in (OrderItemModel, PaymentModel, PaymentJobModel):
            if dependent is not child:
                table = dependent.__table__
                await db_session.execute(delete(table).where(table.c.order_id == financial_rows[parent]))

    table = parent.__table__
    statement = delete(table).where(table.c.id == financial_rows[parent])
    with pytest.raises(IntegrityError, match=constraint) as error:
        async with db_session.begin_nested():
            await db_session.execute(statement)

    assert error.value.orig.sqlstate == "23503"
