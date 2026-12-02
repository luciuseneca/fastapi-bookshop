from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from app.core.config.base import get_settings
from app.order.api.requests.order.create import OrderCreateREQT, OrderItemREQT
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.exceptions.order import OrderDuplicateBookERR, OrderQuantityLimitExceededERR
from app.order.usecase.order.create_checkout import CreateOrderCheckout
from app.order.usecase.order.purchase import BuyBooks
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("book_quantities", "expected_error"),
    [
        ([(1, 1), (1, 1)], OrderDuplicateBookERR),
        ([(1, 3), (2, 3)], OrderQuantityLimitExceededERR),
    ],
)
async def test_checkout_rejects_invalid_items_before_locking_stock(
    monkeypatch, book_quantities, expected_error,
):
    monkeypatch.setattr(get_settings().order, "max_active_checkout_units", 5)
    transaction = Mock(spec=SQLAlchemyTransaction)
    transaction.root.return_value = MagicMock()
    orders = Mock(spec=OrderSQLAlchemyRepository)
    orders.get_by_checkout_intent.return_value = None
    books = Mock(spec=BookSQLAlchemyREPO)
    customers = Mock(spec=CustomerSQLAlchemyREPO)
    customers.get_by_id_for_checkout = AsyncMock(return_value=UserModel(
        id=1, role=UserRoleENUM.CUSTOMER, status=UserStatusENUM.ACTIVE,
    ))
    checkout = Mock(spec=CreateOrderCheckout)
    buy = BuyBooks(transaction, books, customers, orders, checkout)
    data = OrderCreateREQT(items=[
        OrderItemREQT(book_id=book_id, quantity=quantity) for book_id, quantity in book_quantities
    ])

    with pytest.raises(expected_error):
        await buy.buy(1, data, idempotency_key="invalid-request")

    orders.get_pending_reservation_usage.assert_not_awaited()
    books.get_list_by_ids_for_update.assert_not_awaited()
    checkout.create.assert_not_awaited()
