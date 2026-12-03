from datetime import datetime, timezone

from app.core.config.support.redis.cache.customer_schat import customer_chat_cache_key
from app.core.config.support.redis.pubsub import schat_channel
from app.shared.service.infrastructure.base import is_exists
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.websoket import WSMessageKeysEnum, WSMessageTypeEnum
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.exceptions.chat import ChatNotFound
from app.support.exceptions.manager import ManagerNotAssigned

class ManagerLeaveChatUC:
    def __init__(self,
        transaction: SQLAlchemyTransaction,
        redis_keyspace: RedisClient,
        redis_pubsub: RedisPubsub,
        chat_repository: ChatSQLAlchemyRepository,
    ):
        self._transaction = transaction
        self.redis_keyspace = redis_keyspace
        self.redis_pubsub = redis_pubsub
        self.chat_repository = chat_repository

    async def execute(self, manager_id: int, chat_id: int) -> None:
        chat = await is_exists(
            self.chat_repository.get_by_is_not_closed(chat_id=chat_id, for_update=True),
            ChatNotFound(),
        )

        if chat.manager_id != manager_id:
            raise ManagerNotAssigned()

        chat.manager_id = None
        chat.queued_at = datetime.now(timezone.utc)
        chat.queue_topic = chat.queue_topic or "Обращение в поддержку"
        chat.status_version += 1
        user_id, version = chat.user_id, chat.status_version
        await self._transaction.commit()

        await self.redis_keyspace.key.remove(customer_chat_cache_key(user_id))

        await self.redis_pubsub.publish(schat_channel(chat_id), {
            WSMessageKeysEnum.TYPE: WSMessageTypeEnum.STATUS,
            "data": {"status": "queued", "status_version": version},
        })
