from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from dishka import Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER
from app.core.error_handlers import register_error_handlers
from app.product.api.routers.book import book_router
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.models.exploration_impression import BookExplorationImpressionModel
from app.product.db.postgres.models.reco_impression import BookRecoImpressionModel
from app.product.db.postgres.repositories.sqlalchemy.exploration_impression import (
    BookExplorationImpressionSQLAlchemyREPO,
)
from app.product.db.postgres.repositories.sqlalchemy.reco_impression import BookRecoImpressionSQLAlchemyREPO
from app.product.dto.book.main_reco import BookRecommendationDTO, BookRecommendationsDTO, FeedSlot
from app.product.service.infrastructure.query_handlers.book.main_reco import BooksMainRecommendationsQH
from app.product.service.usecase.book.exploration_impression import BookExplorationImpressionUC
from app.product.service.usecase.book.reco_impression import BookRecoImpressionUC
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api import dependencies
from app.user.db.postgres.models import CustomerEventENUM, CustomerEventModel, UserModel
from app.user.dto.customer.authorized import CustomerAuthorizedDTO


class ImpressionTestProvider(Provider):
    session = from_context(AsyncSession, scope=Scope.APP)
    feed = from_context(BooksMainRecommendationsQH, scope=Scope.APP)
    transaction = provide(SQLAlchemyTransaction, scope=Scope.REQUEST)
    repository = provide(BookExplorationImpressionSQLAlchemyREPO, scope=Scope.REQUEST)
    impressions = provide(BookExplorationImpressionUC, scope=Scope.REQUEST)
    recommendation_repository = provide(BookRecoImpressionSQLAlchemyREPO, scope=Scope.REQUEST)
    recommendation_impressions = provide(BookRecoImpressionUC, scope=Scope.REQUEST)


@pytest.fixture
def clean_redis():
    pass


async def add_catalog(db_session):
    readers = [
        UserModel(email=f"exploration-{i}@example.org", username=f"exploration-{i}")
        for i in range(2)
    ]
    author = AuthorModel(slug="exploration-author", name="Автор")
    category = BookCategoryModel(slug="exploration-category", title="Категория")
    books = [
        BookModel(
            title=f"Книга {i}", slug=f"exploration-{i}", price=Decimal("100"),
            author=author, category=category,
        )
        for i in range(3)
    ]
    db_session.add_all([*readers, *books])
    await db_session.flush()
    return readers, books


FEED_PATH = "/api/books/main/recommendations"


@pytest_asyncio.fixture
async def impressions_client(db_session, monkeypatch):
    readers, books = await add_catalog(db_session)
    tokens = {"reader": readers[0].id, "other": readers[1].id}
    page = BookRecommendationsDTO(
        books=[
            BookRecommendationDTO(
                books[0], reason="exploration", source=FeedSlot.EXPLORATION, exploration_kind="new_author",
            ),
            BookRecommendationDTO(books[1], reason="personalized", source=FeedSlot.PERSONALIZED),
            BookRecommendationDTO(books[2], reason="store_selection", source=FeedSlot.POPULAR),
        ],
        next_cursor=None,
        exploration_variant="treatment",
        session_id="feed-session",
        page=2,
    )
    feed = SimpleNamespace(for_customer=AsyncMock(return_value=page))

    def decode(token):
        return CustomerAuthorizedDTO(
            type="access_token", jti=token, exp=1, iat=0,
            sub=tokens[token], role=AUTHORIZED_CUSTOMER,
        )

    monkeypatch.setattr(dependencies, "is_valid_jwt_access_token", decode)
    app = FastAPI()
    app.include_router(book_router, prefix="/api")
    register_error_handlers(app)
    api_session = AsyncSession(
        bind=await db_session.connection(), expire_on_commit=False, join_transaction_mode="create_savepoint",
    )
    container = make_async_container(ImpressionTestProvider(), context={
        AsyncSession: api_session, BooksMainRecommendationsQH: feed,
    })
    setup_dishka(container, app)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, readers, books
    finally:
        await container.close()
        await api_session.close()


@pytest.mark.asyncio
async def test_exploration_impressions_api_is_private_signed_and_idempotent(db_session, impressions_client):
    client, readers, books = impressions_client
    impressions = f"{FEED_PATH}/exploration/impressions"
    response = await client.get(FEED_PATH, headers={"Authorization": "Bearer reader"})
    assert response.status_code == 200
    discovery, regular, _ = response.json()["books"]
    token = discovery["exploration_impression_token"]
    assert token and regular["exploration_impression_token"] is None
    assert await db_session.scalar(select(BookExplorationImpressionModel)) is None

    assert (await client.post(impressions, json={"tokens": [token]})).status_code == 403
    client.headers["Authorization"] = "Bearer other"
    assert (await client.post(impressions, json={"tokens": [token]})).status_code == 204
    assert await db_session.scalar(select(BookExplorationImpressionModel)) is None

    client.headers["Authorization"] = "Bearer reader"
    assert (await client.post(impressions, json={"tokens": []})).status_code == 422
    assert (await client.post(impressions, json={"tokens": [f"{token}x"]})).status_code == 204
    assert await db_session.scalar(select(BookExplorationImpressionModel)) is None
    for submitted in ([token, token], [token]):
        response = await client.post(impressions, json={"tokens": submitted})
        assert response.status_code == 204

    rows = (await db_session.scalars(select(BookExplorationImpressionModel))).all()
    assert [(row.user_id, row.book_id, row.session_id, row.variant, row.kind) for row in rows] == [
        (readers[0].id, books[0].id, "feed-session", "treatment", "new_author"),
    ]


@pytest.mark.asyncio
async def test_recommendation_impressions_keep_only_reported_cards_and_server_metadata(db_session, impressions_client):
    client, (reader, other), books = impressions_client
    impressions = f"{FEED_PATH}/impressions"
    response = await client.get(FEED_PATH, headers={"Authorization": "Bearer reader"})
    assert response.status_code == 200
    discovery_token, unread_token, removed_token = (book["impression_token"] for book in response.json()["books"])
    repository = BookRecoImpressionSQLAlchemyREPO(db_session)
    assert await repository.get_recent_book_ids(reader.id) == set()

    payload = {"tokens": [discovery_token]}
    assert (await client.post(impressions, json=payload)).status_code == 403
    client.headers["Authorization"] = "Bearer other"
    assert (await client.post(impressions, json=payload)).status_code == 204
    client.headers["Authorization"] = "Bearer reader"
    assert (await client.post(impressions, json={"tokens": [discovery_token] * 21})).status_code == 422
    assert (await client.post(impressions, json={"tokens": [f"{discovery_token}x"]})).status_code == 204
    assert await db_session.scalar(select(BookRecoImpressionModel)) is None

    await db_session.execute(delete(BookModel).where(BookModel.id == books[2].id))
    for submitted in ([discovery_token, discovery_token, removed_token], [discovery_token]):
        response = await client.post(impressions, json={"tokens": submitted})
        assert response.status_code == 204

    row = (await db_session.scalars(select(BookRecoImpressionModel))).one()
    assert (row.user_id, row.session_id, row.book_id, row.page, row.position, row.source) == (
        reader.id, "feed-session", books[0].id, 2, 1, "exploration",
    )
    discovery = (await db_session.scalars(select(BookExplorationImpressionModel))).one()
    assert (discovery.book_id, discovery.variant, discovery.kind) == (books[0].id, "treatment", "new_author")
    assert await repository.get_recent_book_ids(reader.id) == {books[0].id}
    assert await repository.get_recent_book_ids(other.id) == set()

    await db_session.execute(update(BookRecoImpressionModel).values(shown_at=row.shown_at - timedelta(days=4)))
    assert (await client.post(impressions, json={"tokens": [unread_token]})).status_code == 204
    assert await repository.get_recent_book_ids(reader.id) == {books[1].id}
    unread = await db_session.get(BookRecoImpressionModel, (reader.id, "feed-session", books[1].id))
    assert (unread.page, unread.position, unread.source) == (2, 2, "personalized")
    assert len((await db_session.scalars(select(BookExplorationImpressionModel))).all()) == 1


@pytest.mark.asyncio
async def test_exploration_report_counts_unique_pairs_within_attribution_window(db_session):
    (control, treatment), books = await add_catalog(db_session)
    now = datetime.now(timezone.utc)
    first_show = now - timedelta(days=10)

    def show(user, book_index, kind, shown_at, session_id):
        return BookExplorationImpressionModel(
            user_id=user.id,
            book_id=books[book_index].id,
            variant="control" if user is control else "treatment",
            kind=kind,
            shown_at=shown_at,
            session_id=session_id,
        )

    def event(user, book_index, event_type, hours_after_show):
        return CustomerEventModel(
            user_id=user.id, book_id=books[book_index].id, event_type=event_type,
            created_at=first_show + timedelta(hours=hours_after_show),
        )

    wishlist = CustomerEventENUM.WISHLIST_ADD
    purchase = CustomerEventENUM.PURCHASE
    db_session.add_all([
        show(control, 0, "random", first_show, "c1"),
        show(control, 0, "random", first_show + timedelta(days=1), "c2"),
        show(treatment, 0, "new_author", first_show, "t1"),
        show(treatment, 0, "random", first_show + timedelta(days=1), "t2"),
        show(treatment, 1, "outside_interests", first_show, "t1"),
        show(treatment, 2, "random", now - timedelta(days=1), "incomplete"),
        event(control, 0, purchase, -1),
        event(control, 0, wishlist, 169),
        event(treatment, 0, wishlist, 1),
        event(treatment, 0, wishlist, 2),
        event(treatment, 0, purchase, 168),
    ])
    report_path = Path(__file__).resolve().parents[3] / "scripts" / "report_discovery_recommendations.sql"
    await db_session.flush()
    rows = (await db_session.execute(text(report_path.read_text()))).mappings().all()
    assert {
        (row["variant"], row["kind"]): (
            row["readers"], row["reader_book_pairs"], row["wishlisted"], row["purchased"],
        )
        for row in rows
    } == {
        ("control", "all"): (1, 1, 0, 0),
        ("control", "random"): (1, 1, 0, 0),
        ("treatment", "all"): (1, 2, 1, 1),
        ("treatment", "new_author"): (1, 1, 1, 1),
        ("treatment", "outside_interests"): (1, 1, 0, 0),
        ("treatment", "book"): (1, 1, 1, 1),
    }
    total = next(row for row in rows if row["variant"] == "treatment" and row["kind"] == "all")
    assert total["wishlist_pct"] == total["purchase_pct"] == Decimal("50.00")
    book = next(row for row in rows if row["kind"] == "book")
    assert (book["book_id"], book["book_title"]) == (books[0].id, books[0].title)
