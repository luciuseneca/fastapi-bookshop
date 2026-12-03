from app.core.config.support.redis.cache.customer_schat import chat_schat_cache_key, customer_chat_cache_key
from app.core.config.support.redis.pubsub import schat_channel
from app.core.config.support.redis.keys.schat_active_msg import customer_active_msg_chat_key
from app.shared.service.infrastructure.base import is_exists
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.chat import ChatRead
from app.support.api.responses.websoket import WSMessageKeysEnum, WSMessageTypeEnum
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.exceptions.chat import ChatNotFound
from app.support.exceptions.manager import ManagerNotAssigned
from app.support.models import ChatModel
from app.support.services.chat.close import close_chat

class CloseChatUC:
    def __init__(self,
        transaction: SQLAlchemyTransaction,
        redis_keyspace: RedisClient,
        redis_pubsub: RedisPubsub,
        chat_repository: ChatSQLAlchemyRepository,
    ):
        self._transaction = transaction
        self.redis_pubsub = redis_pubsub
        self.redis_keyspace = redis_keyspace
        self.chat_repository = chat_repository
    
    async def by_customer(self, user_id: int, *, expected_chat_id: int | None = None) -> None:
        chat = await self.chat_repository.get_by_customer_id(user_id=user_id, for_update=True)
        if chat is None:
            await self.redis_keyspace.key.remove(
                customer_chat_cache_key(user_id), customer_active_msg_chat_key(user_id)
            )
            return

        if expected_chat_id is None or chat.id == expected_chat_id:
            await self._close(chat)

    async def by_manager(self, chat_id: int, manager_id: int) -> ChatRead:
        chat = await is_exists(
            self.chat_repository.get_by_is_not_closed(chat_id=chat_id, for_update=True),
            ChatNotFound(),
        )
        if chat.manager_id != manager_id:
            raise ManagerNotAssigned()
        return await self._close(chat)

    async def _close(self, chat: ChatModel) -> ChatRead:
        close_chat(chat)
        result = ChatRead.model_validate(chat)
        await self._transaction.commit()
        await self.redis_keyspace.key.remove(
            customer_chat_cache_key(result.user_id), chat_schat_cache_key(result.id)
        )
        await self.redis_pubsub.publish(schat_channel(result.id), {
            WSMessageKeysEnum.TYPE: WSMessageTypeEnum.STATUS,
            "data": {"status": result.support_status, "status_version": result.status_version},
        })
        return result
