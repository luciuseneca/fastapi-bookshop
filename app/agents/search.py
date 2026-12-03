from dataclasses import dataclass
from decimal import Decimal

from pydantic import BaseModel, Field
from qdrant_client.models import Filter, HasIdCondition

from app.agents.cache import BookCandidateCache
from app.agents.config.base import (
    AGENT_BOOK_CARD_LIMIT,
    AGENT_FILTER_SEARCH_LIMIT,
    AGENT_RAG_SCORE_THRESHOLD,
    AGENT_RAG_SEARCH_LIMIT,
)
from app.agents.db.repositories.books import AgentBooksSQLAlchemyREPO
from app.product.db.postgres.models.book import BookModel
from app.product.db.qdrant.repositories.books import BooksQdrantREPO
from app.shared.service.infrastructure.ollama.embedder import OllamaEmbedder


class BooksFilterArgs(BaseModel):
    title: str | None = Field(default=None, description="Part of the book title")
    author_name: str | None = Field(default=None, description="Author name or part of it")
    category_name: str | None = Field(default=None, description="Category name or slug")
    price_min: Decimal | None = Field(default=None, ge=0, description="Minimum discounted price")
    price_max: Decimal | None = Field(default=None, ge=0, description="Maximum discounted price")
    rating_min: Decimal | None = Field(default=None, ge=0, le=5, description="Minimum rating")


class BookSearchCriteria(BooksFilterArgs):
    query: str | None = None


class BooksSemanticSearchArgs(BookSearchCriteria):
    query: str = Field(
        min_length=1, description="Standalone query describing the mood, theme or plot",
    )


@dataclass(frozen=True)
class BookSearchResult:
    criteria: BookSearchCriteria
    ids: list[int]


def book_identity(book: BookModel) -> str:
    author = book.author.name if book.author else ""
    return f"{book.title.strip().lower()}|{author.strip().lower()}"


def distinct_books(books: list[BookModel]) -> list[BookModel]:
    editions: dict[str, BookModel] = {}
    for book in books:
        editions.setdefault(book_identity(book), book)
    return list(editions.values())


class BookSearch:
    def __init__(
        self,
        repository: AgentBooksSQLAlchemyREPO,
        vectors: BooksQdrantREPO,
        embedder: OllamaEmbedder,
        cache: BookCandidateCache | None,
    ):
        self._repository = repository
        self._vectors = vectors
        self._embedder = embedder
        self._cache = cache

    async def current_books(
        self,
        criteria: BookSearchCriteria,
        *,
        candidate_ids: list[int] | None = None,
        shown: dict[int, str] | None = None,
        exclude_author_ids: list[int] | None = None,
    ) -> list[BookModel]:
        shown = shown or {}
        return await self._repository.search_by_filters(
            **criteria.model_dump(exclude={"query"}),
            candidate_ids=candidate_ids,
            exclude_ids=shown.keys(),
            exclude_keys=set(shown.values()),
            exclude_author_ids=exclude_author_ids or (),
            limit=AGENT_RAG_SEARCH_LIMIT if candidate_ids is not None else AGENT_FILTER_SEARCH_LIMIT,
        )

    async def find(
        self,
        criteria: BookSearchCriteria,
        *,
        shown: dict[int, str] | None = None,
        exclude_author_ids: list[int] | None = None,
    ) -> list[BookModel]:
        if not criteria.query:
            return await self.current_books(
                criteria, shown=shown, exclude_author_ids=exclude_author_ids,
            )

        query = " ".join(criteria.query.split())
        ids = await self._cache.get(query) if self._cache else []
        vector = None
        if not ids:
            vector = await self._embedder.embed(query)
            ids = await self._semantic_ids(vector)
            if self._cache:
                await self._cache.set(query, ids)

        books = await self.current_books(
            criteria, candidate_ids=ids, shown=shown, exclude_author_ids=exclude_author_ids,
        )
        can_extend = vector is None or len(ids) == AGENT_RAG_SEARCH_LIMIT
        if can_extend and len(distinct_books(books)) < AGENT_BOOK_CARD_LIMIT:
            # Continue past the shared ranking when user exclusions or live filters consume it.
            if vector is None:
                vector = await self._embedder.embed(query)
            more_ids = await self._semantic_ids(vector, [*ids, *(shown or {})])
            books.extend(await self.current_books(
                criteria, candidate_ids=more_ids, shown=shown, exclude_author_ids=exclude_author_ids,
            ))
        return books

    async def _semantic_ids(
        self, vector: list[float], exclude_ids: list[int] | None = None,
    ) -> list[int]:
        points = await self._vectors.get_similar(
            query=vector,
            limit=AGENT_RAG_SEARCH_LIMIT,
            query_filter=Filter(must_not=[HasIdCondition(has_id=exclude_ids)]) if exclude_ids else None,
            with_payload=False,
            score_threshold=AGENT_RAG_SCORE_THRESHOLD,
        )
        return [point.id for point in points if isinstance(point.id, int)]
