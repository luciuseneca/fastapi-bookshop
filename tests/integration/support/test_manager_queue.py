import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI, HTTPException, WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config.user.jwt.roles import AUTHORIZED_MANAGER
from app.core.db.postgres import db_helper
from app.shared.container import RedisProvider
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.support.api import chat_router
from app.support.api.dependencies import get_current_manager
from app.support.api.responses.chat import ChatRead
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.manager import ManagerSQLAlchemyRepository
from app.support.exceptions.chat import ChatNotQueued
from app.support.exceptions.manager import ManagerAlreadyAssigned, ManagerNotAssigned
from app.support.models import ChatMessageModel, ChatMessageSender, ChatModel, EscalationReason
from app.support.service import ManagerChatService
from app.support.usecase.manager.assign_to_chat import AssignManagerToChatUC
from app.support.usecase.manager.handle_messages import HandleManagerMessageUC
from app.support.usecase.manager.leave_chat import ManagerLeaveChatUC
from app.user.db.postgres.models import UserModel, UserRoleENUM


@pytest_asyncio.fixture
async def queue_users(engine, setup_db):
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex

    def user(label, role):
        return UserModel(
            username=f"{label}-{suffix}",
            email=f"{label}-{suffix}@example.test",
            role=role,
        )

    customers = [user(f"buyer{i}", UserRoleENUM.CUSTOMER) for i in range(3)]
    managers = [user(f"manager{i}", UserRoleENUM.MANAGER) for i in range(2)]
    async with session_factory.begin() as session:
        session.add_all(customers + managers)

    try:
        yield customers, managers
    finally:
        async with session_factory.begin() as session:
            await session.execute(delete(UserModel).where(
                UserModel.id.in_([user.id for user in customers + managers])
            ))


@pytest.mark.asyncio
async def test_queue_uses_transfer_time_and_preview_does_not_assign(engine, queue_users):
    customers, (manager, _) = queue_users
    now = datetime.now(timezone.utc)
    async with AsyncSession(engine) as session:
        oldest = ChatModel(
            user_id=customers[0].id,
            queued_at=now - timedelta(hours=2),
            queue_topic="Возврат по заказу #42",
            last_message_at=now - timedelta(hours=1),
        )
        newest = ChatModel(
            user_id=customers[1].id,
            queued_at=now - timedelta(minutes=5),
            queue_topic="Запрос оператора",
            last_message_at=now,
        )
        bot_only = ChatModel(user_id=customers[2].id, last_message_at=now)
        session.add_all([oldest, newest, bot_only])
        await session.flush()
        session.add(ChatMessageModel(chat_id=oldest.id, sender=ChatMessageSender.CUSTOMER, content="Вопрос"))
        await session.flush()

        queue = await ManagerChatService.get_chats(session, manager, "queue")
        assert [chat.id for chat in queue] == [oldest.id, newest.id]
        preview = await ManagerChatService.get_chat_history(session, manager, oldest.id)
        assert [message.content for message in preview] == ["Вопрос"]
        assert oldest.manager_id is None
        assert ChatRead.model_validate(oldest).support_status == "queued"
        assert not await ChatSQLAlchemyRepository(session).can_manager_join(oldest.id, manager.id)

        with pytest.raises(HTTPException) as error:
            await ManagerChatService.get_chat_history(session, manager, bot_only.id)
        assert error.value.status_code == 403


def assignment(session, redis_keys, pubsub):
    return AssignManagerToChatUC(
        transaction=SQLAlchemyTransaction(session),
        redis_keyspace=redis_keys,
        redis_pubsub=pubsub,
        chat_repository=ChatSQLAlchemyRepository(session),
        manager_repository=ManagerSQLAlchemyRepository(session),
    )


@pytest.mark.asyncio
async def test_parallel_claim_has_one_winner_and_one_customer_event(engine, queue_users):
    (customer, *_), managers = queue_users
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory.begin() as session:
        repo = ChatSQLAlchemyRepository(session)
        chat_id = (await repo.get_or_create_by_customer_id(customer.id)).id
        version = await repo.enqueue(chat_id, EscalationReason.OPERATOR_REQUEST, "Запрос оператора")
        assert version == 1
        assert await repo.enqueue(chat_id, EscalationReason.COMPLEX_CASE, "Другая тема") is None

    redis_keys = SimpleNamespace(key=SimpleNamespace(remove=AsyncMock()))
    pubsub = SimpleNamespace(publish=AsyncMock())
    start = asyncio.Barrier(2)

    async def claim(manager):
        async with session_factory() as session:
            await start.wait()
            return await assignment(session, redis_keys, pubsub).execute(manager.id, chat_id)

    outcomes = await asyncio.wait_for(
        asyncio.gather(*(claim(manager) for manager in managers), return_exceptions=True),
        timeout=10,
    )
    assert sum(isinstance(outcome, ManagerAlreadyAssigned) for outcome in outcomes) == 1
    winner, = (outcome for outcome in outcomes if isinstance(outcome, ChatRead))
    assert winner.support_status == "assigned"
    assert winner.status_version == 2
    assert winner.queue_topic == "Запрос оператора"
    assert pubsub.publish.await_count == 1
    assert pubsub.publish.await_args.args[1] == {
        "type": "status", "data": {"status": "assigned", "status_version": 2},
    }

    async with session_factory() as session:
        repo = ChatSQLAlchemyRepository(session)
        loser_id, = (manager.id for manager in managers if manager.id != winner.manager_id)
        assert await repo.can_manager_join(chat_id, winner.manager_id)
        assert not await repo.can_manager_join(chat_id, loser_id)
        retry = await assignment(session, redis_keys, pubsub).execute(winner.manager_id, chat_id)
        assert retry == winner
        assert pubsub.publish.await_count == 1


@pytest.mark.asyncio
async def test_only_assigned_manager_can_reply_and_release_returns_chat_to_queue(engine, queue_users):
    (customer, *_), (manager, other_manager) = queue_users
    redis_keys = SimpleNamespace(key=SimpleNamespace(remove=AsyncMock()))
    pubsub = SimpleNamespace(publish=AsyncMock())
    async with AsyncSession(engine, expire_on_commit=False) as session:
        chat_repo = ChatSQLAlchemyRepository(session)
        chat_id = (await chat_repo.get_or_create_by_customer_id(customer.id)).id
        await session.commit()

        assign = assignment(session, redis_keys, pubsub)
        with pytest.raises(ChatNotQueued):
            await assign.execute(manager.id, chat_id)

        await chat_repo.enqueue(chat_id, EscalationReason.OPERATOR_REQUEST, "Запрос оператора")
        await session.commit()
        assigned = await assign.execute(manager.id, chat_id)

        handler = HandleManagerMessageUC(
            redis_keyspace=redis_keys,
            redis_pubsub=pubsub,
            transaction=SQLAlchemyTransaction(session),
            chat_repository=chat_repo,
            message_repository=SimpleNamespace(save=AsyncMock()),
        )
        with pytest.raises(ManagerNotAssigned):
            await handler.execute(chat_id, other_manager.id, "Ответ")
        handler.message_repository.save.assert_not_awaited()

        await ManagerLeaveChatUC(
            transaction=SQLAlchemyTransaction(session),
            redis_keyspace=redis_keys,
            redis_pubsub=pubsub,
            chat_repository=chat_repo,
        ).execute(manager.id, chat_id)
        released = await session.scalar(select(ChatModel).where(ChatModel.id == chat_id))
        assert released.manager_id is None
        assert released.queued_at >= assigned.queued_at
        assert ChatRead.model_validate(released).support_status == "queued"
        assert pubsub.publish.await_args.args[1] == {
            "type": "status", "data": {"status": "queued", "status_version": 3},
        }


@pytest.mark.asyncio
async def test_manager_preview_and_live_socket_use_distinct_entry_points(engine, queue_users, monkeypatch):
    (customer, *_), (manager, _) = queue_users
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory.begin() as session:
        repo = ChatSQLAlchemyRepository(session)
        chat_id = (await repo.get_or_create_by_customer_id(customer.id)).id
        await repo.enqueue(chat_id, EscalationReason.OPERATOR_REQUEST, "Запрос оператора")

    async def session_dependency() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    class QueueTestProvider(Provider):
        scope = Scope.REQUEST
        transaction = provide(SQLAlchemyTransaction)
        chat_repo = provide(ChatSQLAlchemyRepository)
        manager_repo = provide(ManagerSQLAlchemyRepository)
        assign = provide(AssignManagerToChatUC)

        @provide
        async def session(self) -> AsyncIterator[AsyncSession]:
            async with session_factory() as session:
                yield session

    container = make_async_container(QueueTestProvider(), RedisProvider())

    @asynccontextmanager
    async def lifespan(_app):
        yield
        await container.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(chat_router.support_router)
    app.dependency_overrides[db_helper.session_getter] = session_dependency
    app.dependency_overrides[get_current_manager] = lambda: manager
    setup_dishka(container, app)
    monkeypatch.setattr(
        chat_router,
        "auth_user_ws",
        AsyncMock(return_value=SimpleNamespace(role=AUTHORIZED_MANAGER, sub=str(manager.id))),
    )

    def exercise_panel():
        with TestClient(app) as client:
            url = f"/support/manager/chats/{chat_id}"
            preview = client.get(f"{url}/messages")
            assert preview.status_code == 200 and preview.json() == []
            with pytest.raises(WebSocketDisconnect) as error:
                with client.websocket_connect(f"/support/ws/manager/{chat_id}"):
                    pytest.fail("A preview opened a live connection before the assignment")
            assert error.value.code == 1008

            queue = client.get("/support/manager/chats?status=queue").json()
            assert [chat["id"] for chat in queue] == [chat_id]
            assert queue[0]["support_status"] == "queued"

            assigned = client.post(f"{url}/assign")
            assert assigned.status_code == 200
            assert assigned.json()["support_status"] == "assigned"
            assert client.get("/support/manager/chats?status=queue").json() == []
            with client.websocket_connect(f"/support/ws/manager/{chat_id}"):
                assert client.get(f"{url}/messages").status_code == 200

    await asyncio.to_thread(exercise_panel)
