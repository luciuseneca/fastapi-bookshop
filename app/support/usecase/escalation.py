from app.core.config.support.rabbitmq.routing_keys import LLM_QUEUE
from app.core.config.support.redis.cache.customer_schat import customer_chat_cache_key
from app.core.config.support.redis.pubsub import schat_channel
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
from app.support.services.chat.customer_activity import CustomerChatActivity
from app.support.services.chat.escalation import detect_chat_escalation
from app.support.services.chat.faq import find_faq_answer
from app.support.services.chat.order_help import detect_order_help


_ESCALATION_TOPICS = {
    EscalationReason.OPERATOR_REQUEST: "Запрос оператора",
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
        activity: CustomerChatActivity,
    ):
        self.redis_keyspace = redis_keyspace
        self.redis_pubsub = redis_pubsub
        self.message_repository = message_repository
        self.chat_repository = chat_repository
        self._transaction = transaction
        self._activity = activity

    async def handle_customer_message(
        self, user_id: int, user_text: str, *, expected_chat_id: int | None = None,
    ) -> None:
        await self._activity.check_rate_limit(user_id)
        await self._activity.touch(user_id)

        status_version = None
        bot_data = None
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
                    answer = find_faq_answer(user_text)
                    order_help = detect_order_help(user_text) if answer is None else None
                    if order_help is not None:
                        answer = order_help.content

                    if answer is None:
                        fetch_faq = True
                    else:
                        bot_message = await self.message_repository.save(ChatMessageModel(
                            chat_id=chat_id,
                            sender=ChatMessageSender.BOT,
                            content=answer,
                        ))
                        bot_data = {
                            "id": bot_message.id,
                            "sender": ChatMessageSender.BOT,
                            "content": answer,
                        }
                        if order_help is not None:
                            bot_data["action"] = order_help.action()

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
        elif bot_data is not None:
            await self.redis_pubsub.publish(channel, {
                WSMessageKeysEnum.TYPE: WSMessageTypeEnum.MESSAGE,
                "data": bot_data,
            })
        elif fetch_faq:
            event = ChatCustomerMsgEVT(chat_id=chat_id, message=user_text)
            await publish_rmq(event=event, routing_key=LLM_QUEUE)
