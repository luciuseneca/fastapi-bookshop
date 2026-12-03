import logging
from uuid import UUID

from redis.exceptions import RedisError

from app.core.config.support.redis.cache.customer_schat import customer_chat_cache_key
from app.core.config.support.redis.pubsub import schat_channel
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.websoket import WSMessageTypeEnum
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.dto.customer_chat import CustomerHandoffResult, OrderSupportTopic
from app.support.exceptions.chat import SupportHandoffConflict, SupportOrderNotFound
from app.support.models import ChatMessageModel, ChatMessageSender, ChatModel, EscalationReason
from app.support.services.chat.customer_activity import CustomerChatActivity


logger = logging.getLogger(__name__)

ORDER_TOPIC_LABELS = {
    OrderSupportTopic.RETURN: "Возврат",
    OrderSupportTopic.CANCEL: "Отмена",
    OrderSupportTopic.PAYMENT: "Оплата",
    OrderSupportTopic.DEFECT: "Брак",
}


class CustomerChatHandoff:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        chat_repository: ChatSQLAlchemyRepository,
        message_repository: ChatMsgSQLAlchemyRepository,
        order_repository: OrderSQLAlchemyRepository,
        activity: CustomerChatActivity,
        redis_keyspace: RedisClient,
        redis_pubsub: RedisPubsub,
    ):
        self._transaction = transaction
        self._chats = chat_repository
        self._messages = message_repository
        self._orders = order_repository
        self._activity = activity
        self._redis_keyspace = redis_keyspace
        self._redis_pubsub = redis_pubsub

    @staticmethod
    def _existing_result(chat: ChatModel) -> CustomerHandoffResult:
        if chat.is_closed:
            status = "closed"
        elif chat.manager_id is not None:
            status = "assigned"
        else:
            status = "queued"
        return CustomerHandoffResult(chat.id, status, chat.status_version)

    async def _find_previous(
        self, user_id: int, request_id: UUID | None, content: str
    ) -> CustomerHandoffResult | None:
        if request_id is None:
            return None
        previous = await self._messages.get_chat_for_handoff(user_id, request_id)
        if previous is None:
            return None
        chat, original_content = previous
        if original_content != content:
            raise SupportHandoffConflict()
        return self._existing_result(chat)

    async def execute(
        self,
        *,
        user_id: int,
        description: str,
        order_id: int | None,
        request_id: UUID | None,
        topic: OrderSupportTopic | None,
    ) -> CustomerHandoffResult:
        content = description if order_id is None else f"Заказ №{order_id}\n{description}"
        async with self._transaction:
            previous = await self._find_previous(user_id, request_id, content)
            if previous is not None:
                return previous

            queue_topic = "Запрос оператора"
            reason = EscalationReason.OPERATOR_REQUEST
            if order_id is not None:
                order = await self._orders.get_by_id_for_customer(order_id, user_id, load_items=False)
                if order is None:
                    raise SupportOrderNotFound()
                queue_topic = f"Вопрос по заказу №{order.id}"
                if topic is not None:
                    queue_topic = f"{ORDER_TOPIC_LABELS[topic]} · заказ №{order.id}"
                reason = EscalationReason.COMPLEX_CASE

            await self._activity.check_rate_limit(user_id)
            await self._activity.touch(user_id)
            chat = await self._chats.get_or_create_by_customer_id(user_id, for_update=True)

            previous = await self._find_previous(user_id, request_id, content)
            if previous is not None:
                return previous

            message = await self._messages.save(ChatMessageModel(
                chat_id=chat.id,
                sender=ChatMessageSender.CUSTOMER,
                content=content,
                handoff_request_id=request_id,
            ))
            message_id = message.id
            current = self._existing_result(chat)
            await self._chats.update_last_message_at(chat.id)
            version = await self._chats.enqueue(chat.id, reason, queue_topic)
            result = current if version is None else CustomerHandoffResult(chat.id, "queued", version)

        channel = schat_channel(result.chat_id)
        try:
            await self._redis_keyspace.key.remove(customer_chat_cache_key(user_id))
            await self._redis_pubsub.publish(channel, {
                "type": WSMessageTypeEnum.MESSAGE,
                "data": {"id": message_id, "sender": ChatMessageSender.CUSTOMER, "content": content},
            })
            if version is not None:
                await self._redis_pubsub.publish(channel, {
                    "type": WSMessageTypeEnum.STATUS,
                    "data": {"status": "queued", "status_version": version},
                })
        except RedisError:
            logger.warning("Support handoff saved but live notification failed")

        return result
