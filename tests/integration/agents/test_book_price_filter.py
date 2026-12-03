from decimal import Decimal

import pytest

from app.agents.db.repositories.books import AgentBooksSQLAlchemyREPO
from app.agents.serializers import book_to_dict
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel


@pytest.mark.asyncio
async def test_filter_compares_price_after_discount_and_rounding(db_session):
    book = BookModel(
        slug="discounted-book",
        title="Книга со скидкой",
        author=AuthorModel(slug="author", name="Автор"),
        category=BookCategoryModel(slug="category", title="Категория"),
        price=Decimal("10.01"),
        discount_percent=50,
        quantity=1,
    )
    db_session.add(book)
    await db_session.flush()

    repository = AgentBooksSQLAlchemyREPO(db_session)
    matches = await repository.search_by_filters(
        price_min=Decimal("5.01"),
        price_max=Decimal("5.01"),
    )

    assert [candidate.id for candidate in matches] == [book.id]
    assert book_to_dict(matches[0])["unit_price"] == "5.01"
    assert await repository.search_by_filters(price_max=Decimal("5.005")) == []
