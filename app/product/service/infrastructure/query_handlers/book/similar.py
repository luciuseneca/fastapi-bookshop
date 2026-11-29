import asyncio
import logging

from qdrant_client.http.exceptions import ApiException

from app.product.api.requests.filter_by_similar import BooksFilterSimilarREQT
from app.product.api.responses.book.preview import (
    BooksContentSimilarRESP,
    BooksPreviewPaginationRESP,
    BooksPreviewRESP,
)
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.product.db.qdrant.repositories.books import BooksQdrantREPO
from app.product.exceptions import BookNotFoundERR
from app.product.exceptions.book.content_recommendations_unavailable import (
    BookContentRecommendationsUnavailableERR,
)
from app.shared.api.requests.cursor_pagintaion import CursorMD5RandomPaginationREQT
from app.shared.service.infrastructure.base import is_exists

logger = logging.getLogger(__name__)

CONTENT_SIMILAR_LIMIT = 6
CONTENT_SIMILAR_CANDIDATE_LIMIT = 18
CONTENT_SIMILAR_QDRANT_TIMEOUT = 2


class BookSimilarQH:
    def __init__(self, book_repository: BookSQLAlchemyREPO):
        self.book_repository = book_repository

    async def by_category_and_author(
        self,
        similar: BooksFilterSimilarREQT,
        random_pagination: CursorMD5RandomPaginationREQT,
    ) -> BooksPreviewPaginationRESP:
        books = await self.book_repository.get_similar_list_by_category_and_author_id(
            similar=similar,
            random_pagination=random_pagination,
        )

        return BooksPreviewPaginationRESP(
            books=[BooksPreviewRESP.from_model(book) for book in books.items],
            next=books.next_cursor,
            has_next=books.has_more,
        )


class BookContentSimilarQH:
    def __init__(
        self,
        book_repository: BookSQLAlchemyREPO,
        books_qdrant_repo: BooksQdrantREPO,
    ):
        self.book_repository = book_repository
        self.books_qdrant_repo = books_qdrant_repo

    async def by_content(self, book_slug: str) -> BooksContentSimilarRESP:
        source = await is_exists(
            self.book_repository.get_by_slug(book_slug),
            BookNotFoundERR(),
        )
        if not (source.description and source.description.strip()):
            return BooksContentSimilarRESP(books=[])

        try:
            async with asyncio.timeout(CONTENT_SIMILAR_QDRANT_TIMEOUT):
                candidate_ids = await self.books_qdrant_repo.similar_ids_by_content(
                    book_id=source.id,
                    author_id=source.author_id,
                    limit=CONTENT_SIMILAR_CANDIDATE_LIMIT,
                )
        except (ApiException, TimeoutError) as exc:
            logger.warning("Book content similarity query failed: %s", type(exc).__name__)
            raise BookContentRecommendationsUnavailableERR() from exc

        if not candidate_ids:
            return BooksContentSimilarRESP(books=[])

        candidates = await self.book_repository.get_preview_by_ids(candidate_ids)
        eligible = {
            book.id: book
            for book in candidates
            if book.is_available
            and book.author_id != source.author_id
            and book.description
            and book.description.strip()
        }
        ranked_ids = [book_id for book_id in candidate_ids if book_id in eligible]

        return BooksContentSimilarRESP(
            books=[
                BooksPreviewRESP.from_model(eligible[book_id])
                for book_id in ranked_ids[:CONTENT_SIMILAR_LIMIT]
            ],
        )
