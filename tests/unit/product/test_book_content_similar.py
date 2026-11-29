import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qdrant_client.http.exceptions import ResponseHandlingException

from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.product.db.qdrant.repositories.books import BooksQdrantREPO
from app.product.exceptions import BookNotFoundERR
from app.product.exceptions.book.content_recommendations_unavailable import (
    BookContentRecommendationsUnavailableERR,
)
from app.product.service.infrastructure.query_handlers.book import similar


@pytest.fixture
def repositories():
    books = AsyncMock(spec=BookSQLAlchemyREPO)
    qdrant = AsyncMock(spec=BooksQdrantREPO)
    return books, qdrant


def make_book(book_id, *, author_id=2, description="Аннотация", available=True):
    return SimpleNamespace(
        id=book_id,
        title=f"Книга {book_id}",
        slug=f"book-{book_id}",
        author_id=author_id,
        author=SimpleNamespace(id=author_id, slug=f"author-{author_id}", name="Автор"),
        category=SimpleNamespace(title="Категория"),
        description=description,
        is_available=available,
        img=None,
        price=100,
        quantity=1,
        discount_percent=None,
        issue_year=None,
        rating=0,
        total_sales=0,
        sum_ratings=0,
    )


@pytest.mark.asyncio
async def test_preserves_vector_rank_and_limits_available_books_by_other_authors(repositories):
    books, qdrant = repositories
    books.get_by_slug.return_value = make_book(1, author_id=1)
    qdrant.similar_ids_by_content.return_value = [1, 3, 4, 5, 6, 12, 11, 10, 9, 8, 7, 13]
    books.get_preview_by_ids.return_value = [
        make_book(1, author_id=1),
        make_book(3, author_id=1),
        make_book(4, available=False),
        make_book(6, description="  "),
        *(make_book(book_id) for book_id in range(7, 14)),
    ]

    response = await similar.BookContentSimilarQH(books, qdrant).by_content("book-1")

    assert [book.id for book in response.books] == [12, 11, 10, 9, 8, 7]
    qdrant.similar_ids_by_content.assert_awaited_once_with(book_id=1, author_id=1, limit=18)


@pytest.mark.asyncio
async def test_unknown_book_returns_not_found_without_querying_qdrant(repositories):
    books, qdrant = repositories
    books.get_by_slug.return_value = None

    with pytest.raises(BookNotFoundERR):
        await similar.BookContentSimilarQH(books, qdrant).by_content("missing")

    qdrant.similar_ids_by_content.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("description", [None, "  "])
async def test_book_without_description_has_no_content_recommendations(repositories, description):
    books, qdrant = repositories
    books.get_by_slug.return_value = make_book(1, description=description)

    response = await similar.BookContentSimilarQH(books, qdrant).by_content("book-1")

    assert response.books == []
    qdrant.similar_ids_by_content.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_vector_results_skip_loading_cards(repositories):
    books, qdrant = repositories
    books.get_by_slug.return_value = make_book(1)
    qdrant.similar_ids_by_content.return_value = []

    response = await similar.BookContentSimilarQH(books, qdrant).by_content("book-1")

    assert response.books == []
    books.get_preview_by_ids.assert_not_awaited()


@pytest.mark.asyncio
async def test_vector_backend_error_returns_service_unavailable(repositories):
    books, qdrant = repositories
    books.get_by_slug.return_value = make_book(1)
    qdrant.similar_ids_by_content.side_effect = ResponseHandlingException(
        OSError("test connection failure")
    )

    with pytest.raises(BookContentRecommendationsUnavailableERR):
        await similar.BookContentSimilarQH(books, qdrant).by_content("book-1")


@pytest.mark.asyncio
async def test_slow_vector_lookup_returns_service_unavailable(repositories, monkeypatch):
    books, qdrant = repositories
    books.get_by_slug.return_value = make_book(1)
    monkeypatch.setattr(similar, "CONTENT_SIMILAR_QDRANT_TIMEOUT", 0)

    async def wait_for_qdrant(**kwargs):
        await asyncio.Event().wait()

    qdrant.similar_ids_by_content.side_effect = wait_for_qdrant

    with pytest.raises(BookContentRecommendationsUnavailableERR):
        await similar.BookContentSimilarQH(books, qdrant).by_content("book-1")
