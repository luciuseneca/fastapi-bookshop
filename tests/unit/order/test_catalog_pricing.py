from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agents.serializers import book_to_dict, cart_to_dict, order_to_dict
from app.order.api.responses.cart.base import CartResponse
from app.order.db.models.order import OrderStatusENUM, PaymentStatusENUM
from app.product.api.responses.book.preview import BooksPreviewRESP
from app.shared import pricing


@pytest.fixture(autouse=True)
def catalog_currency(monkeypatch):
    settings = SimpleNamespace(app=SimpleNamespace(catalog_currency="EUR"))
    monkeypatch.setattr(pricing, "get_settings", lambda: settings)


def test_catalog_cart_and_agent_share_discounted_unit_price():
    book = SimpleNamespace(
        id=1,
        slug="book",
        title="Книга",
        price=Decimal("10.01"),
        discount_percent=50,
        quantity=7,
        img=None,
        issue_year=None,
        rating=None,
        total_sales=0,
        sum_ratings=0,
        is_available=True,
        author=SimpleNamespace(id=1, name="Автор", slug="author"),
        category=SimpleNamespace(title="Категория"),
        description=None,
    )
    cart = SimpleNamespace(items=[SimpleNamespace(id=1, book_id=1, book=book, quantity=3)])

    card = BooksPreviewRESP.from_model(book).model_dump(mode="json")
    cart_response = CartResponse.model_validate(cart).model_dump(mode="json")
    agent_book = book_to_dict(book)
    agent_cart = cart_to_dict(cart)

    assert card["price"] == "10.01"
    assert card["unit_price"] == agent_book["unit_price"] == "5.01"
    assert card["currency"] == agent_book["currency"] == "EUR"
    assert cart_response["items"][0]["total_price"] == agent_cart["items"][0]["subtotal"] == "15.03"
    assert cart_response["items"][0]["total_minor_units"] == 1503
    assert cart_response["total_amount"] == agent_cart["total_amount"] == "15.03"
    assert cart_response["currency"] == agent_cart["currency"] == "EUR"
    assert pricing.to_minor_units(Decimal(card["unit_price"])) == 501


@pytest.mark.parametrize("currency", [None, "USD"])
def test_agent_reports_order_currency_from_payment_snapshot(currency):
    order = SimpleNamespace(
        id=1,
        status=OrderStatusENUM.PAID,
        total_amount=Decimal("15.03"),
        created_at=None,
        payment=SimpleNamespace(currency=currency, status=PaymentStatusENUM.SUCCESS),
        items=[],
    )

    assert order_to_dict(order)["currency"] == currency
