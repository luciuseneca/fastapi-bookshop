from decimal import Decimal

import pytest
from dishka import Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.product.book.qdrant_collection_names import BOOKS_COLLECTION
from app.core.error_handlers import register_error_handlers
from app.product.api.routers.book import book_router
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.product.db.qdrant.repositories.books import BooksQdrantREPO
from app.product.service.infrastructure.query_handlers.book.similar import BookContentSimilarQH


class BookContentTestProvider(Provider):
    session = from_context(AsyncSession, scope=Scope.APP)
    qdrant = from_context(AsyncQdrantClient, scope=Scope.APP)
    books = provide(BookSQLAlchemyREPO, scope=Scope.REQUEST)
    books_qdrant = provide(BooksQdrantREPO, scope=Scope.APP)
    similar = provide(BookContentSimilarQH, scope=Scope.REQUEST)


@pytest.fixture
def clean_redis():
    # The content route uses PostgreSQL and Qdrant only.
    pass


@pytest.mark.asyncio
async def test_content_recommendations_http_contract(db_session, monkeypatch):
    source_author = AuthorModel(slug="source-author", name="Первый автор")
    other_author = AuthorModel(slug="other-author", name="Другой автор")
    mystery = BookCategoryModel(slug="mystery", title="Детективы")
    thriller = BookCategoryModel(slug="thriller", title="Триллеры")

    def add_book(slug, author, category, *, available=True):
        book = BookModel(
            slug=slug,
            title=slug,
            description="Расследование исчезновения в небольшом городе",
            author=author,
            category=category,
            price=Decimal("100.00"),
            is_available=available,
        )
        db_session.add(book)
        return book

    source = add_book("source", source_author, mystery)
    unindexed = add_book("unindexed", source_author, mystery)
    same_author = add_book("same-author", source_author, mystery)
    same_category = add_book("same-category", other_author, mystery)
    cross_category = add_book("cross-category", other_author, thriller)
    stale_unavailable = add_book("stale-unavailable", other_author, mystery, available=False)
    distant = add_book("distant", other_author, mystery)
    await db_session.flush()

    def point(book, vector):
        return models.PointStruct(
            id=book.id,
            vector=vector,
            payload={"author_id": book.author_id, "is_available": True},
        )

    app = FastAPI()
    app.include_router(book_router, prefix="/api")
    register_error_handlers(app)
    qdrant = AsyncQdrantClient(":memory:")
    container = make_async_container(
        BookContentTestProvider(),
        context={AsyncQdrantClient: qdrant, AsyncSession: db_session},
    )
    setup_dishka(container, app)
    try:
        await qdrant.create_collection(
            BOOKS_COLLECTION,
            vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE),
        )
        await qdrant.upsert(
            BOOKS_COLLECTION,
            points=[
                point(source, [1.0, 0.0]),
                point(same_author, [0.99, 0.01]),
                point(cross_category, [0.9, 0.1]),
                point(same_category, [0.8, 0.2]),
                point(stale_unavailable, [0.98, 0.02]),
                point(distant, [0.0, 1.0]),
            ],
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/books/source/similar/content")
            assert response.status_code == 200
            assert [book["slug"] for book in response.json()["books"]] == [
                "cross-category",
                "same-category",
            ]
            assert response.json()["books"][0]["author"]["name"] == other_author.name

            response = await client.get(f"/api/books/{unindexed.slug}/similar/content")
            assert response.status_code == 200
            assert response.json() == {"books": []}

            response = await client.get("/api/books/missing/similar/content")
            assert response.status_code == 404

            async def unavailable(*args, **kwargs):
                raise ResponseHandlingException(OSError("test connection failure"))

            monkeypatch.setattr(qdrant, "retrieve", unavailable)
            response = await client.get("/api/books/source/similar/content")
            assert response.status_code == 503
    finally:
        await container.close()
        await qdrant.close()
