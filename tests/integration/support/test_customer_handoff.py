import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock
from urllib.parse import urlencode
from uuid import uuid4

import pytest
import pytest_asyncio
from dishka import Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER, AUTHORIZED_MANAGER
from app.core.error_handlers import register_error_handlers
from app.order.db.models.order import OrderModel
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.chat_router import support_router
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.models import ChatMessageModel, ChatMessageSender, ChatModel
from app.support.services.chat.customer_activity import CustomerChatActivity
from app.support.services.chat.order_help import detect_order_help
from app.support.usecase.customer_handoff import CustomerChatHandoff
from app.support.usecase.query_handlers.customer_orders import CustomerOrdersForSupportQH
from app.support.usecase.query_handlers.filter import ChatFilterQH
from app.support.usecase.query_handlers.messages.filter import ChatMessagesFilterQH
from app.user.api import dependencies
from app.user.db.postgres.models import UserModel
from app.user.dto.customer.authorized import CustomerAuthorizedDTO


OWNER = {"Authorization": "Bearer support-owner"}
OTHER = {"Authorization": "Bearer support-other"}
MANAGER = {"Authorization": "Bearer support-manager"}


class CustomerSupportProvider(Provider):
    scope = Scope.REQUEST
    connection = from_context(AsyncConnection, scope=Scope.APP)
    redis_keyspace = from_context(RedisClient, scope=Scope.APP)
    redis_pubsub = from_context(RedisPubsub, scope=Scope.APP)
    transaction = provide(SQLAlchemyTransaction)
    orders = provide(OrderSQLAlchemyRepository)
    order_options = provide(CustomerOrdersForSupportQH)
    chats = provide(ChatSQLAlchemyRepository)
    messages = provide(ChatMsgSQLAlchemyRepository)
    chat_filter = provide(ChatFilterQH)
    message_filter = provide(ChatMessagesFilterQH)
    activity = provide(CustomerChatActivity)
    handoff = provide(CustomerChatHandoff)

    @provide
    async def session(self, connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
        async with AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint",
        ) as session:
            yield session


@pytest_asyncio.fixture
async def customer_support_app(db_session, redis_connection, monkeypatch):
    owner = UserModel(username="support-owner", email="support-owner@example.test")
    other = UserModel(username="support-other", email="support-other@example.test")
    db_session.add_all([owner, other])
    await db_session.flush()
    orders = [OrderModel(user_id=owner.id, total_amount=Decimal("10.00")) for _ in range(21)]
    foreign_order = OrderModel(user_id=other.id, total_amount=Decimal("10.00"))
    db_session.add_all([*orders, foreign_order])
    await db_session.commit()
    owner_id, other_id = owner.id, other.id

    def decode(token):
        user_id, role = {
            "support-owner": (owner_id, AUTHORIZED_CUSTOMER),
            "support-other": (other_id, AUTHORIZED_CUSTOMER),
            "support-manager": (owner_id, AUTHORIZED_MANAGER),
        }[token]
        return CustomerAuthorizedDTO(type="access_token", jti=token, exp=1, iat=0, sub=user_id, role=role)

    monkeypatch.setattr(dependencies, "is_valid_jwt_access_token", decode)
    pubsub = AsyncMock(spec=RedisPubsub)
    pubsub.subscription = RedisPubsub(redis_connection).subscription
    container = make_async_container(CustomerSupportProvider(), context={
        AsyncConnection: db_session.bind,
        RedisClient: RedisClient(redis_connection),
        RedisPubsub: pubsub,
    })
    app = FastAPI()
    app.include_router(support_router)
    register_error_handlers(app)
    setup_dishka(container, app)
    try:
        yield app, [order.id for order in orders], foreign_order.id, pubsub
    finally:
        await container.close()


@pytest_asyncio.fixture
async def customer_support(customer_support_app):
    app, order_ids, foreign_order_id, pubsub = customer_support_app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, order_ids, foreign_order_id, pubsub


async def connect_to_support(app, **params):
    incoming = iter([{"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1000}])
    outgoing = []

    async def receive():
        return next(incoming)

    async def send(message):
        outgoing.append(message)

    await asyncio.wait_for(app({
        "type": "websocket",
        "path": "/support/ws",
        "headers": [],
        "query_string": urlencode({"token": "support-owner", **params}).encode(),
    }, receive, send), timeout=5)
    return outgoing


@pytest.mark.asyncio
async def test_order_picker_lists_only_own_orders_with_a_cursor(customer_support):
    client, order_ids, foreign_order_id, _ = customer_support
    path = "/support/orders"

    assert (await client.get(path)).status_code == 403
    assert (await client.get(path, headers=MANAGER)).status_code == 403
    first = await client.get(path, headers=OWNER)
    assert first.status_code == 200
    page = first.json()
    assert [order["id"] for order in page["orders"]] == sorted(order_ids, reverse=True)[:20]
    assert all(set(order) == {"id", "created_at"} for order in page["orders"])
    second = await client.get(path, headers=OWNER, params={"before_id": page["next_before_id"]})
    assert [order["id"] for order in second.json()["orders"]] == [min(order_ids)]
    assert second.json()["next_before_id"] is None
    other = await client.get(path, headers=OTHER)
    assert [order["id"] for order in other.json()["orders"]] == [foreign_order_id]


@pytest.mark.asyncio
async def test_chat_history_separates_closed_and_active_chats_and_checks_owner(
    db_session, customer_support, customer_support_app,
):
    client, _, _, _ = customer_support
    owners = dict((await db_session.execute(select(UserModel.username, UserModel.id))).all())
    owner_id, other_id = owners["support-owner"], owners["support-other"]
    closed_at = datetime.now(UTC)
    closed = [ChatModel(user_id=owner_id, is_closed=True, closed_at=closed_at) for _ in range(21)]
    active = ChatModel(user_id=owner_id)
    foreign = ChatModel(user_id=other_id, is_closed=True, closed_at=closed_at)
    db_session.add_all([*closed, active, foreign])
    await db_session.flush()
    order_prompt = detect_order_help("Хочу вернуть книгу из заказа").content
    archived_message = ChatMessageModel(chat_id=closed[-1].id, sender=ChatMessageSender.BOT, content=order_prompt)
    active_messages = [
        ChatMessageModel(chat_id=active.id, sender=ChatMessageSender.CUSTOMER, content=f"Сообщение {number}")
        for number in range(51)
    ]
    db_session.add_all([archived_message, *active_messages])
    await db_session.commit()

    assert (await client.get("/support/history")).status_code == 403
    first = (await client.get("/support/history", headers=OWNER)).json()
    assert [chat["id"] for chat in first["chats"]] == [chat.id for chat in reversed(closed[1:])]
    second = (await client.get("/support/history", headers=OWNER, params={"before_id": first["next_before_id"]})).json()
    assert [chat["id"] for chat in second["chats"]] == [closed[0].id]
    assert second["next_before_id"] is None

    archive_path = f"/support/chats/{closed[-1].id}/messages"
    archive = (await client.get(archive_path, headers=OWNER)).json()
    assert [message["id"] for message in archive["messages"]] == [archived_message.id]
    assert archive["messages"][0]["action"] is None
    assert (await client.get(archive_path, headers=OTHER)).status_code == 404
    assert (await client.get(archive_path, headers=MANAGER)).status_code == 403

    active_path = f"/support/chats/{active.id}/messages"
    latest = (await client.get(active_path, headers=OWNER)).json()
    assert [message["id"] for message in latest["messages"]] == [message.id for message in active_messages[1:]]
    older = (await client.get(active_path, headers=OWNER, params={"before_id": latest["next_before_id"]})).json()
    assert [message["id"] for message in older["messages"]] == [active_messages[0].id]
    assert older["next_before_id"] is None
    assert (await client.get(active_path, headers=OTHER)).status_code == 404

    app, *_ = customer_support_app
    for params in ({}, {"resume_chat_id": active.id}):
        accept, snapshot = await connect_to_support(app, **params)
        assert accept["type"] == "websocket.accept"
        history = json.loads(snapshot["text"])
        assert history["type"] == "history"
        assert history["data"]["chat_id"] == active.id
        assert [message["id"] for message in history["data"]["messages"]] == [
            message.id for message in active_messages[1:]
        ]
        assert history["data"]["next_before_id"] == active_messages[1].id

    for chat_id in (closed[-1].id, foreign.id):
        _, close = await connect_to_support(app, resume_chat_id=chat_id)
        assert close == {"type": "websocket.close", "code": 1000, "reason": "chat closed"}


@pytest.mark.asyncio
async def test_handoff_checks_owner_and_persists_the_edited_description_once(db_session, customer_support):
    client, order_ids, foreign_order_id, pubsub = customer_support
    path = "/support/handoff"
    body = {"description": "Уточните статус возврата.", "request_id": str(uuid4()), "topic": "return"}
    foreign = await client.post(path, headers=OWNER, json={**body, "order_id": foreign_order_id})
    missing = await client.post(path, headers=OWNER, json={**body, "order_id": max(order_ids) + 10_000})
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    assert (await client.post(path, headers=OWNER, json=body)).status_code == 422
    assert (await client.post(path, headers=MANAGER, json={**body, "order_id": order_ids[0]})).status_code == 403
    assert list((await db_session.scalars(select(ChatModel))).all()) == []
    await db_session.rollback()

    order_id = order_ids[0]
    response = await client.post(path, headers=OWNER, json={**body, "order_id": order_id})
    duplicate = await client.post(path, headers=OWNER, json={**body, "order_id": order_id})
    assert response.status_code == duplicate.status_code == 200
    assert response.json() == duplicate.json()
    conflict = await client.post(
        path, headers=OWNER, json={**body, "order_id": order_id, "description": "Исправленное описание."},
    )
    assert conflict.status_code == 409
    state = response.json()
    assert state["chat_status"] == "queued"
    assert state["status_version"] == 1

    chat = await db_session.get(ChatModel, state["chat_id"])
    assert chat.queued_at is not None
    assert chat.queue_topic == f"Возврат · заказ №{order_id}"
    messages = list((await db_session.scalars(
        select(ChatMessageModel).where(ChatMessageModel.chat_id == chat.id)
    )).all())
    assert [message.content for message in messages] == [f"Заказ №{order_id}\n{body['description']}"]
    assert pubsub.publish.await_count == 2
