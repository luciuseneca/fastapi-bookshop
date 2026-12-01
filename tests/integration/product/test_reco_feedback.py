from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from dishka import Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER
from app.core.error_handlers import register_error_handlers
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentMethodENUM,
    PaymentModel,
    PaymentStatusENUM,
)
from app.order.db.models.wishlist import WishlistModel
from app.product.api.routers.book import book_router
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.product.db.postgres.models.book import BookPopularityStatsModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.product.db.postgres.repositories.sqlalchemy.reco_feedback import BookRecoFeedbackSQLAlchemyREPO
from app.product.dto.book.main_reco import BookMainRecoCursorDTO
from app.product.service.infrastructure.query_handlers.book.main_reco import (
    BookMainExplorationReco,
    BookMainNewReco,
    BookMainPopularReco,
    BookPersonalizedReco,
    ColdCandidateDTO,
)
from app.product.service.usecase.book.reco_feedback import BookRecoFeedbackUC
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api import dependencies
from app.user.db.postgres.models import CustomerEventENUM, CustomerEventModel, UserModel
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.user.dto.customer.reco_profile import CustomerRecoProfileDTO


class FeedbackTestProvider(Provider):
    session = from_context(AsyncSession, scope=Scope.APP)
    transaction = provide(SQLAlchemyTransaction, scope=Scope.REQUEST)
    repository = provide(BookRecoFeedbackSQLAlchemyREPO, scope=Scope.REQUEST)
    feedback = provide(BookRecoFeedbackUC, scope=Scope.REQUEST)


@pytest.fixture
def clean_redis():
    pass


async def add_catalog(db_session: AsyncSession, count: int) -> tuple[list[UserModel], list[BookModel]]:
    users = [
        UserModel(email=f"reader-{i}@example.org", username=f"reader-{i}")
        for i in range(2)
    ]
    author = AuthorModel(slug="feedback-author", name="Автор")
    category = BookCategoryModel(slug="feedback-category", title="Категория")
    books = [
        BookModel(
            title=f"Книга {i}", slug=f"feedback-{i}", price=Decimal("100.00"),
            author=author, category=category, random_key=i,
        )
        for i in range(1, count + 1)
    ]
    db_session.add_all([*users, *books])
    await db_session.flush()
    return users, books


@pytest.mark.asyncio
async def test_new_recommendations_page_by_publication_year_after_old_catalog_import(db_session):
    users, books = await add_catalog(db_session, count=18)
    recent_books, undated_books, imported_books = books[:6], books[6:12], books[12:]
    year = datetime.now(timezone.utc).year
    for book in recent_books:
        book.issue_year = year
    for book in imported_books:
        book.issue_year = 1985
    await db_session.flush()

    @asynccontextmanager
    async def sessions():
        yield db_session

    source = BookMainNewReco(SimpleNamespace(session_factory=sessions))
    profile = CustomerRecoProfileDTO(
        user_id=users[0].id, top_categories=[], top_authors=[], category_scores={},
        author_scores={}, recent_searches=[], interacted_books=[],
    )
    cursor = BookMainRecoCursorDTO.initial(seed=2, session_id="test")
    picks, last = await source.get(1, cursor, profile, [])
    assert picks[0] in {book.id for book in recent_books}

    picked_ids = picks.copy()
    for _ in books:
        cursor = replace(cursor, page=cursor.page + 1, new_last=last)
        picks, last = await source.get(1, cursor, profile, [])
        if not picks:
            break
        picked_ids.extend(picks)

    assert not picks
    assert len(set(picked_ids)) == len(picked_ids)
    assert set(picked_ids).intersection(book.id for book in imported_books)
    assert set(picked_ids).intersection(book.id for book in undated_books)
    year_by_id = {book.id: book.issue_year for book in books}
    sort_keys = [(-(year_by_id[book_id] or 0), book_id) for book_id in picked_ids]
    assert sort_keys == sorted(sort_keys)


@pytest.mark.asyncio
async def test_hidden_api_is_idempotent_paginated_and_private(db_session, monkeypatch):
    users, books = await add_catalog(db_session, count=21)
    tokens = {"reader": users[0].id, "other": users[1].id}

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
    container = make_async_container(FeedbackTestProvider(), context={AsyncSession: api_session})
    setup_dishka(container, app)
    path = "/api/books/main/recommendations/hidden"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(path)).status_code == 403
            client.headers["Authorization"] = "Bearer reader"
            for book in books:
                assert (await client.put(f"{path}/{book.id}")).status_code == 204
            assert (await client.put(f"{path}/{books[0].id}")).status_code == 204
            assert (await client.put(f"{path}/{max(book.id for book in books) + 1}")).status_code == 404

            response = await client.get(path)
            assert response.status_code == 200
            first = response.json()
            assert first["has_next"]
            assert [book["id"] for book in first["books"]] == [book.id for book in books[:0:-1]]

            other = {"Authorization": "Bearer other"}
            assert (await client.get(path, headers=other)).json()["books"] == []
            assert (await client.delete(f"{path}/{books[0].id}", headers=other)).status_code == 204
            second = (await client.get(path, params={"id_cursor": first["next"]})).json()
            assert not second["has_next"]
            assert [book["id"] for book in second["books"]] == [books[0].id]

            for _ in range(2):
                assert (await client.delete(f"{path}/{books[0].id}")).status_code == 204
            assert (await client.get(path, params={"id_cursor": first["next"]})).json()["books"] == []
    finally:
        await container.close()
        await api_session.close()


@pytest.mark.asyncio
async def test_all_main_feed_sources_exclude_the_hidden_book(db_session):
    users, books = await add_catalog(db_session, count=2)
    user, hidden, available = users[0], *books
    feedback_repo = BookRecoFeedbackSQLAlchemyREPO(db_session)
    await feedback_repo.hide(user.id, hidden.id)
    db_session.add_all([
        BookPopularityStatsModel(book_id=book.id, stat_date=date.today(), popularity_score=Decimal("2"))
        for book in books
    ])
    await db_session.flush()

    @asynccontextmanager
    async def sessions():
        yield db_session

    db_helper = SimpleNamespace(session_factory=sessions)
    cold = Mock(get=AsyncMock(return_value=[
        ColdCandidateDTO(book.id, book.category_id, book.author_id, 1.0, 1.0, 1.0)
        for book in books
    ]))
    profile = CustomerRecoProfileDTO(
        user_id=user.id, top_categories=[], top_authors=[], category_scores={},
        author_scores={}, recent_searches=[], interacted_books=[],
    )
    cursor = BookMainRecoCursorDTO.initial(seed=2, session_id="test")
    feedback = await feedback_repo.for_customer(user.id)
    assert feedback.hidden_ids == {hidden.id}
    assert feedback.weight(available.author_id, available.category_id) == pytest.approx(0.75 * 0.90)

    personalized = BookPersonalizedReco(db_helper, Mock(), Mock(), cold)
    for selected, history in (([], []), ([available.category_id], []), ([], [available.category_id])):
        profile.selected_category_ids = selected
        profile.top_categories = history
        picks, _ = await personalized.get(user.id, 1, cursor, profile, [], feedback=feedback)
        assert picks == [available.id]
    picks, _ = await BookMainNewReco(db_helper).get(1, cursor, profile, [], feedback=feedback)
    assert picks == [available.id]
    picks, _, used_stats = await BookMainPopularReco(db_helper, cold).get(
        1, cursor, [], user_id=user.id, feedback=feedback,
    )
    assert picks == [available.id]
    assert used_stats
    picks, _ = await BookMainExplorationReco(db_helper).get(1, cursor, [], user_id=user.id)
    assert picks == [available.id]

    await feedback_repo.restore(user.id, hidden.id)
    feedback = await feedback_repo.for_customer(user.id)
    assert feedback.hidden_ids == set()
    assert feedback.weight(available.author_id, available.category_id) == 1


@pytest.mark.asyncio
async def test_all_main_feed_sources_exclude_books_from_confirmed_payments(db_session):
    users, books = await add_catalog(db_session, count=24)
    awaiting_payment, bought_by_another_user, *purchased = books
    old_date = datetime(2024, 1, 1, tzinfo=timezone.utc)
    price = Decimal("100.00")

    def add_order(user, ordered_books, order_status, payment_status):
        total = price * len(ordered_books)
        db_session.add(OrderModel(
            user_id=user.id,
            total_amount=total,
            status=order_status,
            created_at=old_date,
            items=[OrderItemModel(book_id=book.id, price=price) for book in ordered_books],
            payment=PaymentModel(
                amount=total,
                method=PaymentMethodENUM.CARD,
                status=payment_status,
                created_at=old_date,
                updated_at=old_date,
            ),
        ))

    user, other_user = users
    add_order(user, purchased[2:], OrderStatusENUM.PAID, PaymentStatusENUM.SUCCESS)
    add_order(user, purchased[:1], OrderStatusENUM.SHIPPED, PaymentStatusENUM.SUCCESS)
    add_order(user, purchased[:2], OrderStatusENUM.DELIVERED, PaymentStatusENUM.SUCCESS)
    add_order(user, [awaiting_payment], OrderStatusENUM.PENDING, PaymentStatusENUM.PENDING)
    add_order(other_user, [bought_by_another_user], OrderStatusENUM.PAID, PaymentStatusENUM.SUCCESS)
    await db_session.flush()

    repo = BookSQLAlchemyREPO(db_session)
    excluded = await repo.get_purchased_ids_for_customer(user.id)
    assert excluded == {book.id for book in purchased}
    assert await repo.get_purchased_ids_for_customer(other_user.id) == {bought_by_another_user.id}
    expected = {awaiting_payment.id, bought_by_another_user.id}
    excluded_ids = list(excluded)

    @asynccontextmanager
    async def sessions():
        yield db_session

    db_helper = SimpleNamespace(session_factory=sessions)
    cold = Mock(get=AsyncMock(return_value=[
        ColdCandidateDTO(book.id, book.category_id, book.author_id, 1.0, 1.0, 1.0)
        for book in books
    ]))
    profile = CustomerRecoProfileDTO(
        user_id=user.id, top_categories=[], top_authors=[], category_scores={},
        author_scores={}, recent_searches=[], interacted_books=[],
    )
    cursor = BookMainRecoCursorDTO.initial(seed=2, session_id="test")
    feedback = await BookRecoFeedbackSQLAlchemyREPO(db_session).for_customer(user.id)

    personalized = BookPersonalizedReco(db_helper, Mock(), Mock(), cold)
    for selected, history in (([], []), ([books[0].category_id], []), ([], [books[0].category_id])):
        profile.selected_category_ids = selected
        profile.top_categories = history
        picks, _ = await personalized.get(user.id, 2, cursor, profile, excluded_ids, feedback=feedback)
        assert set(picks) == expected

    popular = BookMainPopularReco(db_helper, cold)
    picks, _, used_stats = await popular.get(2, cursor, excluded_ids, user_id=user.id, feedback=feedback)
    assert set(picks) == expected
    assert not used_stats

    db_session.add_all([
        BookPopularityStatsModel(
            book_id=book.id, stat_date=date.today(), popularity_score=Decimal(2 if book.id in excluded else 1),
        )
        for book in books
    ])
    await db_session.flush()
    picks, _, used_stats = await popular.get(2, cursor, excluded_ids, user_id=user.id, feedback=feedback)
    assert set(picks) == expected
    assert used_stats

    picks, _ = await BookMainNewReco(db_helper).get(2, cursor, profile, excluded_ids, feedback=feedback)
    assert set(picks) == expected
    picks, _ = await BookMainExplorationReco(db_helper).get(2, cursor, excluded_ids, user_id=user.id)
    assert set(picks) == expected


@pytest.mark.asyncio
async def test_targeted_exploration_and_random_control(db_session):
    users, books = await add_catalog(db_session, count=1)
    user, other_user = users
    known_book = books[0]
    favorite = known_book.category
    new_author = AuthorModel(slug="discovery-author", name="Новый автор")
    wishlist_author = AuthorModel(slug="wishlist-author", name="Автор из избранного")
    purchased_author = AuthorModel(slug="purchased-author", name="Автор купленной книги")
    selected = BookCategoryModel(slug="selected-genre", title="Выбранный жанр")
    read = BookCategoryModel(slug="read-genre", title="Знакомый жанр")
    outside = BookCategoryModel(slug="outside-genre", title="Незнакомый жанр")

    def book(key, category, *, author=new_author, is_available=True):
        return BookModel(
            title=f"Книга {key}", slug=f"discovery-{key}", price=Decimal("100.00"),
            author=author, category=category, random_key=key,
            is_available=is_available,
        )

    excluded = book(2, favorite)
    hidden = book(3, favorite)
    unavailable = book(4, favorite, is_available=False)
    same_wishlisted_author = book(5, favorite, author=wishlist_author)
    same_purchased_author = book(6, favorite, author=purchased_author)
    new_author_book = book(7, favorite)
    explicit_interest = book(8, selected)
    habitual_genre = book(9, read)
    interacted = book(10, outside)
    outside_book = book(11, outside)
    wishlisted = book(12, favorite, author=wishlist_author)
    purchased = book(13, favorite, author=purchased_author)
    db_session.add_all([
        excluded, hidden, unavailable, same_wishlisted_author, same_purchased_author,
        new_author_book, explicit_interest, habitual_genre, interacted, outside_book,
        wishlisted, purchased,
    ])
    await db_session.flush()
    await BookRecoFeedbackSQLAlchemyREPO(db_session).hide(user.id, hidden.id)
    db_session.add(WishlistModel(user_id=user.id, book_id=wishlisted.id))

    # Старые взаимодействия с автором остаются в БД после выхода из окна профиля.
    db_session.add_all([
        CustomerEventModel(
            user_id=reader.id, book_id=seen_book.id,
            author_id=seen_book.author_id, category_id=seen_book.category_id,
            event_type=CustomerEventENUM.VIEW,
        )
        for reader, seen_book in ((user, known_book), (other_user, new_author_book))
    ])
    await db_session.flush()

    @asynccontextmanager
    async def sessions():
        yield db_session

    exploration = BookMainExplorationReco(SimpleNamespace(session_factory=sessions))
    cursor = BookMainRecoCursorDTO.initial(seed=2, session_id="discovery")
    cursor.exploration_last_random_key = 0
    profile = CustomerRecoProfileDTO(
        user_id=user.id, top_categories=[favorite.id], top_authors=[],
        category_scores={favorite.id: 2, read.id: 1}, author_scores={},
        recent_searches=[], interacted_books=[interacted.id],
        selected_category_ids=[selected.id],
    )

    excluded_ids = [excluded.id, purchased.id]
    purchased_ids = {purchased.id}
    control, control_key = await exploration.get(2, cursor, excluded_ids, user_id=user.id)
    assert control == [known_book.id, same_wishlisted_author.id]
    assert control_key == 5

    treatment, treatment_key = await exploration.get_targeted(
        2, cursor, excluded_ids, profile=profile, purchased_ids=purchased_ids,
    )
    assert treatment == {new_author_book.id: "new_author", outside_book.id: "outside_interests"}
    assert treatment_key == 0

    fallback, fallback_key = await exploration.get_targeted(
        2, cursor, [*excluded_ids, outside_book.id], profile=profile, purchased_ids=purchased_ids,
    )
    assert fallback == {new_author_book.id: "new_author", known_book.id: "random"}
    assert fallback_key == 1

    cursor.exploration_last_random_key = 10
    rotation, rotation_key = await exploration.get(
        2, cursor, [*excluded_ids, wishlisted.id], user_id=user.id,
    )
    assert rotation == [outside_book.id, known_book.id]
    assert rotation_key == 1
