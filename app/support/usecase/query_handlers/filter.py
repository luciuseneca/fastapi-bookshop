from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.support.api.responses.chat import ChatRead
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository


CLOSED_CHATS_PAGE_SIZE = 20


class ClosedChatSummary(BaseModel):
    id: int
    closed_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ClosedChatPage(BaseModel):
    chats: list[ClosedChatSummary]
    next_before_id: int | None


class ChatFilterQH:
    def __init__(
        self, chat_repository: ChatSQLAlchemyRepository, transaction: SQLAlchemyTransaction
    ):
        self.chat_repository = chat_repository
        self._transaction = transaction

    async def get_or_create_customer_chat(self, user_id: int) -> ChatRead:
        async with self._transaction:
            chat = await self.chat_repository.get_or_create_by_customer_id(user_id)
            return ChatRead.model_validate(chat)

    async def get_customer_chat(self, user_id: int, chat_id: int) -> ChatRead | None:
        chat = await self.chat_repository.get_for_customer(user_id, chat_id)
        return ChatRead.model_validate(chat) if chat else None

    async def get_closed_customer_chats(self, user_id: int, before_id: int | None) -> ClosedChatPage:
        rows = await self.chat_repository.get_closed_for_customer(
            user_id, before_id=before_id, limit=CLOSED_CHATS_PAGE_SIZE + 1,
        )
        chats = [ClosedChatSummary.model_validate(chat) for chat in rows[:CLOSED_CHATS_PAGE_SIZE]]
        return ClosedChatPage(
            chats=chats,
            next_before_id=chats[-1].id if len(rows) > CLOSED_CHATS_PAGE_SIZE else None,
        )
