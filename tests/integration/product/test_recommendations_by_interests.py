from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.dto.book.main_reco import BookMainRecoCursorDTO
from app.product.service.infrastructure.query_handlers.book.main_reco import BookPersonalizedReco
from app.user.dto.customer.reco_profile import CustomerRecoProfileDTO


@pytest.fixture
def clean_redis():
    pass


@pytest.mark.asyncio
async def test_cold_start_represents_small_selected_sections_and_excludes_ineligible_books(db_session):
    author = AuthorModel(slug="interest-author", name="Автор")
    fiction = BookCategoryModel(slug="fiction", title="Художественная литература")
    science = BookCategoryModel(slug="science", title="Наука")
    art = BookCategoryModel(slug="art", title="Искусство")

    def add_book(slug, category, *, available=True):
        book = BookModel(
            slug=slug, title=slug, author=author, category=category,
            price=Decimal("100.00"), is_available=available,
        )
        db_session.add(book)
        return book

    fiction_books = [add_book(f"fiction-{index}", fiction) for index in range(16)]
    science_book = add_book("science-book", science)
    unavailable = add_book("unavailable", science, available=False)
    seen = add_book("seen", science)
    purchased = add_book("purchased", science)
    outside = add_book("outside", art)
    await db_session.flush()

    @asynccontextmanager
    async def sessions():
        yield db_session

    reco = BookPersonalizedReco(
        SimpleNamespace(session_factory=sessions), Mock(), Mock(), Mock(),
    )
    profile = CustomerRecoProfileDTO(
        user_id=1, top_categories=[art.id], top_authors=[],
        category_scores={}, author_scores={}, recent_searches=[], interacted_books=[],
        purchased_books=[purchased.id], selected_category_ids=[fiction.id, science.id],
    )
    ids, _ = await reco.get(
        user_id=1, limit=4, cursor=BookMainRecoCursorDTO.initial(seed=2, session_id="test"),
        profile=profile, excluded_ids=[seen.id],
    )
    assert len(set(ids)) == 4
    assert science_book.id in ids
    assert {unavailable.id, seen.id, purchased.id, outside.id}.isdisjoint(ids)
    assert (set(ids) - {science_book.id}) <= {book.id for book in fiction_books}
