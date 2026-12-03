from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from uuid import UUID
from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO
from app.support.models import ChatMessageModel, ChatModel

class ChatMsgSQLAlchemyRepository(BaseSQLAlchemyREPO[ChatMessageModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=ChatMessageModel,
        )

    async def get_chat_for_handoff(self, user_id: int, request_id: UUID) -> tuple[ChatModel, str] | None:
        stmt = (
            select(ChatModel, self.model.content)
            .join(self.model, self.model.chat_id == ChatModel.id)
            .where(ChatModel.user_id == user_id, self.model.handoff_request_id == request_id)
            .order_by(ChatModel.id.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).one_or_none()
        return (row[0], row[1]) if row is not None else None

    async def get_customer_messages(
        self, user_id: int, chat_id: int, *, before_id: int | None, limit: int,
    ) -> list[ChatMessageModel]:
        stmt = (
            select(self.model)
            .join(ChatModel, self.model.chat_id == ChatModel.id)
            .where(ChatModel.user_id == user_id, self.model.chat_id == chat_id)
        )
        if before_id is not None:
            stmt = stmt.where(self.model.id < before_id)
        return list(await self.session.scalars(stmt.order_by(self.model.id.desc()).limit(limit)))
