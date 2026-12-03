from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.support.api.responses.chat import ChatRead
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository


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

    async def get_chat(self, chat_id: int) -> ChatRead | None:
        chat = await self.chat_repository.get_by_id(chat_id)
        return ChatRead.model_validate(chat) if chat else None
