from app.core.config.support.rabbitmq.routing_keys import LLM_QUEUE
from app.core.config.support.redis.cache.customer_schat import customer_chat_cache_key
from app.core.config.support.redis.keys.rate_limit_schat import (
    RATE_LIMIT_MSG_SCHAT_MAX,
    RATE_LIMIT_MSG_SCHAT_TTL,
    SCHAT_MUTE_TTL,
    SCHAT_VIOLATIONS_MAX,
    SCHAT_VIOLATIONS_TTL,
    rate_limit_msg_schat_key,
    schat_mute_key,
    schat_violations_key,
)
from app.core.config.support.redis.pubsub import schat_channel
from app.core.config.support.redis.keys.schat_active_msg import CUSTOMER_ACTIVE_MSG_SCHAT_TLL, customer_active_msg_chat_key
from app.shared.service.infrastructure.base import is_exists
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.rabbitmq.producer import publish_rmq
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.websoket import WSMessageKeysEnum, WSMessageTypeEnum
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.exceptions.chat import ChatNotFound
from app.support.dto.events.customer_msg import ChatCustomerMsgEVT
from app.support.models import ChatMessageModel, ChatMessageSender, EscalationReason
from app.support.exceptions.message import SChatCustomerMuted, TooManySChatMessages
from app.support.services.chat.escalation import detect_chat_escalation


_ESCALATION_TOPICS = {
    EscalationReason.OPERATOR_REQUEST: "Запрос оператора",
    EscalationReason.COMPLEX_CASE: "Сложный вопрос",
    EscalationReason.PROFANITY: "Обращение в поддержку",
}


class ChatEscalationUC:
    def __init__(
        self,
        redis_keyspace: RedisClient,
        redis_pubsub: RedisPubsub,
        transaction: SQLAlchemyTransaction,
        chat_repository: ChatSQLAlchemyRepository,
        message_repository: ChatMsgSQLAlchemyRepository,
    ):
        self.redis_keyspace = redis_keyspace
        self.redis_pubsub = redis_pubsub
        self.message_repository = message_repository
        self.chat_repository = chat_repository
        self._transaction = transaction

    async def _touch_chat_idle(self, user_id: int):
        await self.redis_keyspace.string.add(
            customer_active_msg_chat_key(user_id),
            str(user_id),
            ex=CUSTOMER_ACTIVE_MSG_SCHAT_TLL,
        )

    async def _register_spam_violation(self, user_id: int) -> None:
        key = schat_violations_key(user_id)

        violations = await self.redis_keyspace.string.incr(key)

        if violations == 1:
            await self.redis_keyspace.string.expire(key, SCHAT_VIOLATIONS_TTL)

        if violations >= SCHAT_VIOLATIONS_MAX:
            await self.redis_keyspace.string.add(
                schat_mute_key(user_id),
                "1",
                ex=SCHAT_MUTE_TTL,
            )
            await self.redis_keyspace.key.remove(key)
            raise SChatCustomerMuted()

    async def _check_customer_antispam(self, user_id: int) -> None:
        if await self.redis_keyspace.key.exists(schat_mute_key(user_id)):
            raise SChatCustomerMuted()

        key = rate_limit_msg_schat_key(user_id)

        count = await self.redis_keyspace.string.incr(key)

        if count == 1:
            await self.redis_keyspace.string.expire(key, RATE_LIMIT_MSG_SCHAT_TTL)
        if count > RATE_LIMIT_MSG_SCHAT_MAX:
            await self._register_spam_violation(user_id)
            raise TooManySChatMessages()

    async def handle_customer_message(
        self, user_id: int, user_text: str, *, expected_chat_id: int | None = None,
    ) -> None:
        await self._check_customer_antispam(user_id)
        await self._touch_chat_idle(user_id)

        status_version = None
        fetch_faq = False

        async with self._transaction:
            chat = await is_exists(
                self.chat_repository.get_by_customer_id(user_id, for_update=True),
                ChatNotFound(),
            )
            if expected_chat_id is not None and chat.id != expected_chat_id:
                raise ChatNotFound()
            chat_id = chat.id
            message = await self.message_repository.save(ChatMessageModel(
                chat_id=chat_id,
                sender=ChatMessageSender.CUSTOMER,
                content=user_text,
            ))
            message_id = message.id

            if chat.queued_at is None and chat.manager_id is None:
                reason = detect_chat_escalation(user_text)
                if reason is not None:
                    status_version = await self.chat_repository.enqueue(
                        chat_id, reason, _ESCALATION_TOPICS[reason]
                    )
                else:
                    fetch_faq = True

            await self.chat_repository.update_last_message_at(chat_id=chat_id)

        channel = schat_channel(chat_id)
        await self.redis_pubsub.publish(channel, {
            WSMessageKeysEnum.TYPE: WSMessageTypeEnum.MESSAGE,
            "data": {"id": message_id, "sender": ChatMessageSender.CUSTOMER, "content": user_text},
        })

        if status_version is not None:
            await self.redis_keyspace.key.remove(customer_chat_cache_key(user_id))
            await self.redis_pubsub.publish(channel, {
                WSMessageKeysEnum.TYPE: WSMessageTypeEnum.STATUS,
                "data": {"status": "queued", "status_version": status_version},
            })
        elif fetch_faq:
            event = ChatCustomerMsgEVT(chat_id=chat_id, message=user_text)
            await publish_rmq(event=event, routing_key=LLM_QUEUE)
