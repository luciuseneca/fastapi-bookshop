import logging

from httpx import HTTPError
from qdrant_client.http.exceptions import ApiException

from app.core.config.shared.llm.failed import LLM_FAILED
from app.core.config.support.redis.pubsub import schat_channel
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.db.qdrant.base_repository import BaseQdrantREPO
from app.shared.service.infrastructure.ollama.embedder import OllamaEmbedder
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.responses.websoket import WSMessageKeysEnum, WSMessageTypeEnum
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.models import ChatMessageModel, ChatMessageSender
from app.support.services.chat.faq import find_faq_answer

logger = logging.getLogger(__name__)


class BotAnswerUC:
    def __init__(
        self,
        chat_repository: ChatSQLAlchemyRepository,
        message_repository: ChatMsgSQLAlchemyRepository,
        transaction: SQLAlchemyTransaction,
        redis_pubsub: RedisPubsub,
        faq_qdrant_repository: BaseQdrantREPO,
        embedder: OllamaEmbedder,
    ):
        self._transaction = transaction
        self.chat_repository = chat_repository
        self.message_repository = message_repository
        self.redis_pubsub = redis_pubsub
        self.faq_qdrant_repository = faq_qdrant_repository
        self._embedder = embedder

    async def _search_faq(self, user_message: str) -> str:
        try:
            query_vector = await self._embedder.embed(user_message)
            matches = await self.faq_qdrant_repository.get_similar(
                query=query_vector,
                limit=5,
                score_threshold=0.5,
            )
        except (ApiException, HTTPError, TimeoutError, ValueError, IndexError, KeyError):
            logger.warning("Support FAQ search is unavailable")
            return LLM_FAILED

        for match in matches:
            question = (match.payload or {}).get("question")
            if isinstance(question, str) and (answer := find_faq_answer(question)) is not None:
                return answer

        return LLM_FAILED

    async def generate(self, user_message: str, chat_id: int) -> None:
        async with self._transaction:
            chat = await self.chat_repository.get_by_is_not_closed(chat_id)
            if chat is None or chat.queued_at is not None or chat.manager_id is not None:
                return

        answer = find_faq_answer(user_message) or await self._search_faq(user_message)

        async with self._transaction:
            chat = await self.chat_repository.get_by_is_not_closed(chat_id, for_update=True)
            if chat is None or chat.queued_at is not None or chat.manager_id is not None:
                return

            message = await self.message_repository.save(ChatMessageModel(
                chat_id=chat_id,
                sender=ChatMessageSender.BOT,
                content=answer,
            ))
            message_id = message.id
            await self.chat_repository.update_last_message_at(chat_id=chat_id)

        await self.redis_pubsub.publish(schat_channel(chat_id), {
            WSMessageKeysEnum.TYPE: WSMessageTypeEnum.MESSAGE,
            "data": {"id": message_id, "sender": ChatMessageSender.BOT, "content": answer},
        })
