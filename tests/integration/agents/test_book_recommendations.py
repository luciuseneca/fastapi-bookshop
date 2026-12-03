import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from langchain_core.messages import AIMessage
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.cache import BookCandidateCache
from app.agents.container import AgentProvider
from app.agents.db.repositories.books import AgentBooksSQLAlchemyREPO
from app.agents.graph.router import RouteDecision
from app.agents.graph.state import AgentIntentENUM
from app.agents.memory import RedisAgentChatHistory, ShownBooksTracker
from app.agents.service import AgentChatService
from app.core.db.postgres import DatabaseHelper
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.usecase.cart.add_item import AddBookToCart
from app.product.db.postgres.models import AuthorModel, BookCategoryModel, BookModel
from app.shared.container import DBProvider
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.db.postgres.models import UserModel


async def seed_books(session, suffix=""):
    category = BookCategoryModel(slug=f"fantasy{suffix}", title="Фантастика")
    authors = [AuthorModel(slug=f"author-{i}{suffix}", name=f"Автор {i}") for i in range(1, 4)]
    books = [
        BookModel(
            title=title, slug=f"book-{index}{suffix}", category=category, author=authors[author],
            price=Decimal(price), rating=Decimal(rating), quantity=5,
            description=f"{title} — приключение на далёкой планете.",
        )
        for index, (title, author, price, rating) in enumerate([
            ("Орбита", 0, "20.00", "5.00"),
            ("Орбита", 0, "19.00", "4.95"),  # Другое издание той же книги
            ("Спутник", 0, "22.00", "4.90"),
            ("Станция", 1, "23.00", "4.80"),
            ("Атлас", 0, "20.00", "4.70"),
            ("Пролёт", 2, "19.99", "4.60"),
            ("Рубеж", 2, "24.00", "4.50"),
            ("Перигей", 2, "17.50", "4.40"),
        ])
    ]
    session.add_all(books)
    await session.flush()
    return books


def make_service(session, redis_connection, tool_name, args, candidate_ids=(), *, cart=None):
    redis = RedisClient(redis_connection)
    model = Mock()
    answer = AIMessage(content="", tool_calls=[{
        "name": tool_name, "args": args, "id": "book-search", "type": "tool_call",
    }])
    invoke = AsyncMock(side_effect=lambda _: answer.model_copy(deep=True))
    model.bind_tools.return_value = SimpleNamespace(ainvoke=invoke)
    classifier = AsyncMock(return_value=RouteDecision(intent=AgentIntentENUM.BOOK_SEARCH))
    router = Mock()
    router.with_structured_output.return_value = SimpleNamespace(ainvoke=classifier)
    llm = SimpleNamespace(chat_model=lambda: model, router_model=lambda: router, small_chat_model=lambda: model)
    vectors = SimpleNamespace(get_similar=AsyncMock(return_value=[SimpleNamespace(id=i) for i in candidate_ids]))
    tracker = ShownBooksTracker(redis)
    cart = cart or SimpleNamespace(add=AsyncMock(return_value="Спутник"))
    service = AgentChatService(
        llm_factory=llm, embedder=SimpleNamespace(embed=AsyncMock(return_value=[0.1])),
        books_qdrant_repo=vectors, agent_books_repo=AgentBooksSQLAlchemyREPO(session),
        order_repo=None, add_to_cart_uc=cart, history=RedisAgentChatHistory(redis),
        shown_books=tracker, candidate_cache=BookCandidateCache(redis),
    )
    return service, tracker, cart, classifier, vectors


async def result(service, message, user_id=1, **kwargs):
    events = [event async for event in service.stream_chat(user_id=user_id, message=message, **kwargs)]
    assert events[-1]["event"] == "done", events
    return json.loads(events[-1]["data"])


def ids(result):
    return [card["id"] for card in result["books"]]


@pytest.mark.asyncio
async def test_filter_cards_keep_display_order_and_skip_editions_on_more(db_session, redis_connection):
    first, duplicate, second, third, fourth, fifth, sixth, _ = await seed_books(db_session)
    service, tracker, cart, classifier, _ = make_service(
        db_session, redis_connection, "filter_books", {"category_name": "Фантастика"},
    )
    selection = await result(service, "Подберите фантастику")
    selection_id = selection["book_selection_id"]
    assert ids(selection) == [first.id, second.id, third.id]
    assert selection["books"][0]["slug"] == first.slug
    assert all(card["reason"] and card["currency"] for card in selection["books"])
    assert (await tracker.load(1)).seen.keys() == {first.id, second.id, third.id}

    await db_session.execute(update(BookModel).where(BookModel.id == second.id).values(price=Decimal("18.00")))
    comparison = await result(service, "Сравнить эти две", book_selection_id=selection_id)
    assert "Спутник» дешевле на 2.00" in comparison["answer"]
    await result(service, "Добавь вторую", book_selection_id=selection_id)
    cart.add.assert_awaited_once_with(user_id=1, book_id=second.id, require_in_stock=True)
    assert "недоступна" in (await result(service, "Добавь вторую", user_id=2, book_selection_id=selection_id))["answer"]

    more = await result(service, "Покажи ещё", book_selection_id=selection_id)
    assert ids(more) == [fourth.id, fifth.id, sixth.id]
    assert duplicate.id not in (await tracker.load(1)).seen
    assert "недоступна" in (await result(service, "Добавь вторую", book_selection_id=selection_id))["answer"]
    cart.add.assert_awaited_once()
    classifier.assert_awaited_once()


@pytest.mark.asyncio
async def test_actions_find_strictly_cheaper_books_and_change_authors(db_session, redis_connection):
    first, _, _, _, _, cheaper, other, cheapest = await seed_books(db_session)
    service, _, _, _, _ = make_service(
        db_session, redis_connection, "filter_books", {"title": first.title, "author_name": first.author.name},
    )
    selected = await result(service, "Книги автора с названием Орбита")
    assert ids(selected) == [first.id]

    cheaper_result = await result(service, "Похожее, но дешевле", book_selection_id=selected["book_selection_id"])
    # The original author filter still applies, so the cheapest matching book is another edition of the same title.
    # It was excluded by title and author, and the equally priced alternative is outside the budget.
    assert "books" not in cheaper_result

    by_other = await result(service, "Другой автор", book_selection_id=selected["book_selection_id"])
    assert cheaper.id in ids(by_other) and other.id in ids(by_other)
    assert all(card["author"] != first.author.name for card in by_other["books"])
    cheaper_result = await result(service, "Похожее, но дешевле", book_selection_id=by_other["book_selection_id"])
    assert ids(cheaper_result) == [cheapest.id]
    anchor_price = Decimal(by_other["books"][0]["unit_price"])
    assert Decimal(cheaper_result["books"][0]["unit_price"]) < anchor_price


@pytest.mark.asyncio
async def test_semantic_cache_rechecks_price_filters_and_stock_before_sse_done(db_session, redis_connection):
    first, _, second, third, fourth, fifth, sixth, _ = await seed_books(db_session)
    service, tracker, _, _, vectors = make_service(
        db_session, redis_connection, "semantic_search_books",
        {"query": "приключения на далёкой планете", "price_max": "25.00"},
        [book.id for book in (first, second, third, fourth, fifth, sixth)],
    )
    initial = await result(service, "Фантастика про космос дешевле 25")
    assert ids(initial) == [first.id, second.id, third.id]

    await db_session.execute(update(BookModel).where(BookModel.id == first.id).values(discount_percent=25))
    stream = service.stream_chat(user_id=2, message="Фантастика про космос дешевле 25")
    assert (await anext(stream))["event"] == "tool"
    assert not (await tracker.load(2)).seen
    await db_session.execute(update(BookModel).where(BookModel.id == second.id).values(quantity=0))
    await db_session.execute(update(BookModel).where(BookModel.id == third.id).values(price=Decimal("30.00")))
    event = await anext(stream)
    payload = json.loads(event["data"])
    assert event["event"] == "done"
    assert ids(payload) == [first.id, fourth.id, fifth.id]
    assert payload["books"][0]["unit_price"] == "15.00"
    assert "приключение" in payload["books"][0]["reason"]
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    vectors.get_similar.assert_awaited_once()


class AgentTestDatabaseProvider(Provider):
    helper = from_context(DatabaseHelper, scope=Scope.APP, override=True)


@pytest.mark.asyncio
async def test_ordinal_add_commits_and_checks_live_stock(engine, setup_db, redis_connection):
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex
    async with sessions.begin() as seed:
        books = await seed_books(seed, suffix)
        customer = UserModel(username=f"reader-{suffix}", email=f"reader-{suffix}@example.test")
        seed.add(customer)
        await seed.flush()

    container = make_async_container(
        DBProvider(), AgentProvider(), AgentTestDatabaseProvider(),
        context={DatabaseHelper: SimpleNamespace(session_factory=sessions)},
        skip_validation=True,
    )
    try:
        async with container(scope=Scope.REQUEST) as request:
            reads = await request.get(AsyncSession)
            cart = await request.get(AddBookToCart)
            service, _, _, _, _ = make_service(
                reads, redis_connection, "filter_books", {"category_name": f"fantasy{suffix}"}, cart=cart,
            )
            selection = await result(service, "Подберите фантастику", user_id=customer.id)

        async with container(scope=Scope.REQUEST) as request:
            reads = await request.get(AsyncSession)
            cart = await request.get(AddBookToCart)
            service, _, _, _, _ = make_service(reads, redis_connection, "filter_books", {}, cart=cart)
            added = await result(
                service, "Добавь вторую", user_id=customer.id, book_selection_id=selection["book_selection_id"],
            )
            assert added["answer"] == "«Спутник» добавлена в корзину."

        async with sessions.begin() as writer:
            await writer.execute(update(BookModel).where(BookModel.id == books[2].id).values(quantity=0))
        async with container(scope=Scope.REQUEST) as request:
            reads = await request.get(AsyncSession)
            cart = await request.get(AddBookToCart)
            service, _, _, _, _ = make_service(reads, redis_connection, "filter_books", {}, cart=cart)
            missing = await result(
                service, "Добавь вторую", user_id=customer.id, book_selection_id=selection["book_selection_id"],
            )
            assert missing["answer"] == "Эта книга сейчас недоступна."

        async with sessions() as reader:
            line, = await CartSQLAlchemyRepository(reader).get_checkout_items(customer.id)
            assert (line.book_id, line.quantity) == (books[2].id, 1)
    finally:
        await container.close()
        async with sessions.begin() as cleanup:
            await cleanup.execute(delete(UserModel).where(UserModel.id == customer.id))
            await cleanup.execute(delete(BookModel).where(BookModel.id.in_([book.id for book in books])))
            await cleanup.execute(delete(AuthorModel).where(AuthorModel.id.in_({book.author_id for book in books})))
            await cleanup.execute(delete(BookCategoryModel).where(BookCategoryModel.id == books[0].category_id))
