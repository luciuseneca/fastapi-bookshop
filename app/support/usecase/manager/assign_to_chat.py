from app.core.config.support.redis.cache.customer_schat import customer_chat_cache_key
from app.core.config.support.redis.pubsub import schat_channel
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.chat import ChatRead
from app.support.api.responses.websoket import WSMessageKeysEnum, WSMessageTypeEnum
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.manager import ManagerSQLAlchemyRepository
from app.support.exceptions.chat import ChatNotFound, ChatNotQueued
from app.support.exceptions.manager import ManagerAlreadyAssigned, ManagerNotFound
from app.user.db.postgres.models import UserStatusENUM

class AssignManagerToChatUC:
    def __init__(self,
        transaction: SQLAlchemyTransaction,
        redis_keyspace: RedisClient,
        redis_pubsub: RedisPubsub,
        chat_repository: ChatSQLAlchemyRepository,
        manager_repository: ManagerSQLAlchemyRepository,
    ):
        self._transaction = transaction
        self.redis_keyspace = redis_keyspace
        self.redis_pubsub = redis_pubsub
        self.chat_repository = chat_repository
        self.manager_repository = manager_repository

    async def execute(self, manager_id: int, chat_id: int) -> ChatRead:
        manager = await self.manager_repository.get_by_id(manager_id=manager_id)
        if manager is None or manager.status != UserStatusENUM.ACTIVE:
            raise ManagerNotFound()

        chat = await self.chat_repository.assign_queued_chat(chat_id, manager_id)
        if chat is None:
            current = await self.chat_repository.get_by_is_not_closed(chat_id=chat_id)
            if current is None:
                raise ChatNotFound()
            if current.manager_id == manager_id:
                return ChatRead.model_validate(current)
            if current.manager_id is not None:
                raise ManagerAlreadyAssigned()
            raise ChatNotQueued()

        result = ChatRead.model_validate(chat)
        await self._transaction.commit()
        await self.redis_keyspace.key.remove(customer_chat_cache_key(result.user_id))
        await self.redis_pubsub.publish(schat_channel(result.id), {
            WSMessageKeysEnum.TYPE: WSMessageTypeEnum.STATUS,
            "data": {"status": result.support_status, "status_version": result.status_version},
        })
        return result
