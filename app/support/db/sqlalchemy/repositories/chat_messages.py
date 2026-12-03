from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import List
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

    async def get_list_by_chat_and_customer_id(self, user_id: int) -> List[ChatMessageModel]:
        stmt = (
            select(self.model).join(
                ChatModel, self.model.chat_id == ChatModel.id
            ).where(
                ChatModel.user_id == int(user_id)
            ).order_by(ChatMessageModel.created_at, ChatMessageModel.id)
        )

        result = await self.session.execute(stmt)
        return result.scalars().all()
