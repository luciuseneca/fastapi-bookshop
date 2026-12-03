from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.core.config.support.llm.faq import FAQ_DATA
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.chat import ChatRead
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.models import EscalationReason
from app.support.services.chat.close import close_chat
from app.support.services.chat.customer_activity import CustomerChatActivity
from app.support.usecase.bot_answer import BotAnswerUC
from app.support.usecase.escalation import ChatEscalationUC
from app.support.usecase.query_handlers.messages.filter import ChatMessagesFilterQH
from app.user.db.postgres.models import UserModel


@pytest.mark.asyncio
async def test_faq_order_guidance_and_explicit_operator_request_share_one_chat(
    db_session, transaction, redis_connection
):
    user = UserModel(username="support-faq-buyer", email="support-faq-buyer@example.test")
    db_session.add(user)
    await db_session.flush()
    user_id = user.id
    chats = ChatSQLAlchemyRepository(db_session)
    messages = ChatMsgSQLAlchemyRepository(db_session)
    chat_id = (await chats.get_or_create_by_customer_id(user_id)).id
    await db_session.commit()

    redis = RedisClient(redis_connection)
    pubsub = AsyncMock(spec=RedisPubsub)
    support = ChatEscalationUC(
        redis_keyspace=redis,
        redis_pubsub=pubsub,
        transaction=transaction,
        chat_repository=chats,
        message_repository=messages,
        activity=CustomerChatActivity(redis),
    )

    faq_question = "Какие условия возврата?"
    action_request = "Хочу вернуть книгу из заказа"
    await support.handle_customer_message(user_id, faq_question)
    await support.handle_customer_message(user_id, action_request)

    history = await ChatMessagesFilterQH(messages).get_customer_chat_messages(
        user_id, chat_id, allow_actions=True,
    )
    assert [message.sender for message in history.messages] == ["user", "bot", "user", "bot"]
    assert history.messages[1].content == FAQ_DATA[0]["answer"]
    assert history.messages[3].action["topic"] == "return"
    assert ChatRead.model_validate(await chats.get_by_id(chat_id)).support_status == "bot"
    await db_session.commit()

    await support.handle_customer_message(user_id, "Позовите человека.")
    chat = await chats.get_by_id(chat_id)
    assert ChatRead.model_validate(chat).support_status == "queued"
    assert chat.queue_topic == "Запрос оператора"
    assert pubsub.publish.await_args.args[1] == {
        "type": "status",
        "data": {"status": "queued", "status_version": 1},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("final_state", ["queued", "assigned", "closed"])
async def test_bot_rechecks_chat_state_after_vector_search(engine, setup_db, final_state):
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex

    async with sessions.begin() as session:
        user = UserModel(username=f"support-{suffix}", email=f"support-{suffix}@example.test")
        session.add(user)
        await session.flush()
        chat = await ChatSQLAlchemyRepository(session).get_or_create_by_customer_id(user.id)
        chat_id, initial_activity = chat.id, chat.last_message_at
        user_id = user.id

    async def embed(_message):
        async with sessions.begin() as session:
            chats = ChatSQLAlchemyRepository(session)
            if final_state == "closed":
                close_chat(await chats.get_by_is_not_closed(chat_id, for_update=True))
            else:
                await chats.enqueue(chat_id, EscalationReason.OPERATOR_REQUEST, "Запрос оператора")
                if final_state == "assigned":
                    await chats.assign_queued_chat(chat_id, user_id)
        return [0.1, 0.2]

    pubsub = AsyncMock(spec=RedisPubsub)
    try:
        async with sessions() as session:
            bot = BotAnswerUC(
                chat_repository=ChatSQLAlchemyRepository(session),
                message_repository=ChatMsgSQLAlchemyRepository(session),
                transaction=SQLAlchemyTransaction(session),
                redis_pubsub=pubsub,
                faq_qdrant_repository=SimpleNamespace(get_similar=AsyncMock(return_value=[])),
                embedder=SimpleNamespace(embed=embed),
            )
            await bot.generate("Каковы ваши правила по оптовым покупкам?", chat_id=chat_id)
            assert not await bot.message_repository.get_customer_messages(
                user_id, chat_id, before_id=None, limit=1,
            )
            chat = await bot.chat_repository.get_by_id(chat_id)
            assert ChatRead.model_validate(chat).support_status == final_state
            assert chat.last_message_at == initial_activity
            pubsub.publish.assert_not_awaited()
    finally:
        async with sessions.begin() as session:
            await session.execute(delete(UserModel).where(UserModel.id == user_id))
