from asyncio import Lock
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, ConnectError, MockTransport, Response
from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.base import get_settings
from app.core.db.postgres import DatabaseHelper
from app.product.api.routers.book import book_router
from app.product.container import product_providers
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.models.book import BookPopularityStatsModel
from app.product.dto.book.main_reco import BookMainRecoCursorDTO
from app.shared.container import DBProvider, ElasticsearchProvider, OllamaProvider, SettingsProvider
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.api.dependencies import auth_customer
from app.user.api.requests.customer.auth import CustomerAuthorizedREQT
from app.user.container import ClientProvider
from app.user.db.postgres.models import CustomerEventENUM, CustomerEventModel, UserModel
from app.user.db.qdrant.repositories.customer.reco_profile import CUSTOMER_RECO_PROFILE_COLLECTION
from app.user.services.infrastructure.customer.reco_profile import CustomerPersonalBooksRecoProfileCache


class RecoFallbackProvider(Provider):
    db_helper = from_context(DatabaseHelper, scope=Scope.APP, override=True)
    db_session = from_context(AsyncSession, scope=Scope.APP, override=True)
    redis = from_context(RedisClient, scope=Scope.APP)
    qdrant = from_context(AsyncQdrantClient, scope=Scope.APP)


@pytest.mark.asyncio
async def test_main_feed_uses_postgres_when_qdrant_profile_read_fails(db_session, redis_connection, monkeypatch):
    now = datetime.now(timezone.utc)
    reader = UserModel(email="fallback@example.org", username="fallback-reader")
    author = AuthorModel(slug="fallback-author", name="Автор")
    category = BookCategoryModel(slug="fallback-genre", title="Категория")
    popular = BookModel(
        title="Популярная книга", slug="fallback-popular", price=Decimal("100"),
        author=author, category=category, created_at=now - timedelta(days=365), issue_year=now.year - 10,
    )
    fresh = BookModel(
        title="Новое издание", slug="fallback-new", price=Decimal("100"),
        author=author, category=category, created_at=now, issue_year=now.year,
    )
    db_session.add_all([reader, popular, fresh])
    await db_session.flush()
    db_session.add_all([
        CustomerEventModel(
            user_id=reader.id, book_id=popular.id, category_id=category.id,
            author_id=author.id, event_type=CustomerEventENUM.VIEW, weight=0.5,
        ),
        BookPopularityStatsModel(book_id=popular.id, stat_date=now.date(), popularity_score=Decimal("2")),
    ])
    await db_session.flush()

    sessions_lock = Lock()

    @asynccontextmanager
    async def session_factory():
        # Источники работают параллельно, а тестовые данные видны в одной транзакции.
        async with sessions_lock:
            yield db_session

    profile_reads = []

    def qdrant_response(request):
        assert request.url.path == f"/collections/{CUSTOMER_RECO_PROFILE_COLLECTION}/points"
        profile_reads.append(request)
        if len(profile_reads) == 1:
            raise ConnectError("Qdrant is unavailable", request=request)
        return Response(200, json={"result": [], "status": "ok", "time": 0.0})

    qdrant = AsyncQdrantClient(
        url="http://qdrant.test", transport=MockTransport(qdrant_response), check_compatibility=False,
    )
    redis = RedisClient(redis_connection)
    cache = CustomerPersonalBooksRecoProfileCache(redis)
    assert await cache.get_vector(reader.id) is None
    monkeypatch.setattr(get_settings().app, "discovery_treatment_percent", 0)
    app = FastAPI()
    app.include_router(book_router)
    app.dependency_overrides[auth_customer] = lambda: CustomerAuthorizedREQT(
        type="access_token", jti="test", exp=1, iat=0, sub=reader.id,
    )
    container = make_async_container(
        DBProvider(), ElasticsearchProvider(), OllamaProvider(), SettingsProvider(),
        *product_providers, ClientProvider(), RecoFallbackProvider(),
        context={
            AsyncSession: db_session,
            DatabaseHelper: SimpleNamespace(session_factory=session_factory),
            RedisClient: redis,
            AsyncQdrantClient: qdrant,
        },
    )
    setup_dishka(container, app)
    path = "/books/main/recommendations"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # У seed 24 первые слоты — популярная книга и новинка.
            initial_cursor = BookMainRecoCursorDTO.initial(seed=24, session_id="qdrant-outage")
            response = await client.get(path, params={"encoded_cursor": initial_cursor.encode()})
            assert response.status_code == 200
            page = response.json()
            assert [book["id"] for book in page["books"]] == [popular.id, fresh.id]
            assert page["books"][0]["reason"]["code"] == "popular"
            assert page["books"][1]["reason"]["code"] == "new_read_category"
            assert len(profile_reads) == 1
            assert await cache.get_vector(reader.id) is None

            response = await client.get(path, params={"encoded_cursor": page["next_cursor"]})
            assert response.status_code == 200
            assert response.json()["books"] == []
            assert len(profile_reads) == 2
    finally:
        await container.close()
        await qdrant.close()
