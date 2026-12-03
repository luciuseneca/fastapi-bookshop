from datetime import datetime, timezone
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO
from app.support.models import ChatModel, EscalationReason
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM


class ChatSQLAlchemyRepository(BaseSQLAlchemyREPO[ChatModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=ChatModel,
        )

    async def get_by_customer_id(
        self, user_id: int, *, for_update: bool = False
    ) -> ChatModel | None:
        stmt = select(self.model).where(
            self.model.user_id == user_id,
            self.model.is_closed.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_or_create_by_customer_id(
        self, user_id: int, *, for_update: bool = False
    ) -> ChatModel:
        create = (
            insert(self.model)
            .values(user_id=user_id)
            .on_conflict_do_nothing(
                index_elements=[self.model.user_id],
                index_where=self.model.is_closed.is_(False),
            )
            .returning(self.model)
        )
        while True:
            chat = await self.get_by_customer_id(user_id, for_update=for_update)
            if chat is not None:
                return chat

            chat = (await self.session.execute(create)).scalar_one_or_none()
            if chat is not None:
                return chat

    async def get_for_customer(self, user_id: int, chat_id: int) -> ChatModel | None:
        return await self.session.scalar(
            select(self.model).where(self.model.user_id == user_id, self.model.id == chat_id)
        )

    async def get_closed_for_customer(
        self, user_id: int, *, before_id: int | None, limit: int,
    ) -> list[ChatModel]:
        stmt = select(self.model).where(
            self.model.user_id == user_id,
            self.model.is_closed.is_(True),
        )
        if before_id is not None:
            stmt = stmt.where(self.model.id < before_id)
        return list(await self.session.scalars(stmt.order_by(self.model.id.desc()).limit(limit)))

    async def is_handled_by_bot(self, chat_id: int, *, for_update: bool = False) -> bool:
        stmt = select(self.model.id).where(
            self.model.id == chat_id,
            self.model.is_closed.is_(False),
            self.model.queued_at.is_(None),
            self.model.manager_id.is_(None),
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.scalar(stmt)) is not None

    async def update_last_message_at(self, chat_id: int) -> None:
        stmt = (
            update(self.model)
            .where(self.model.id == chat_id)
            .values(last_message_at=datetime.now(timezone.utc))
        )
        await self.session.execute(stmt)

    async def enqueue(
        self, chat_id: int, reason: EscalationReason, topic: str
    ) -> int | None:
        stmt = (
            update(self.model)
            .where(
                self.model.id == chat_id,
                self.model.is_closed.is_(False),
                self.model.manager_id.is_(None),
                self.model.queued_at.is_(None),
            )
            .values(
                escalation_reason=reason,
                queued_at=func.clock_timestamp(),
                queue_topic=topic,
                status_version=self.model.status_version + 1,
            )
            .returning(self.model.status_version)
            .execution_options(synchronize_session=False)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def assign_queued_chat(self, chat_id: int, manager_id: int) -> ChatModel | None:
        stmt = (
            update(self.model)
            .where(
                self.model.id == chat_id,
                self.model.is_closed.is_(False),
                self.model.manager_id.is_(None),
                self.model.queued_at.is_not(None),
            )
            .values(manager_id=manager_id, status_version=self.model.status_version + 1)
            .returning(self.model)
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def can_manager_join(self, chat_id: int, manager_id: int) -> bool:
        stmt = (
            select(self.model.id)
            .join(UserModel, UserModel.id == self.model.manager_id)
            .where(
                self.model.id == chat_id,
                self.model.is_closed.is_(False),
                UserModel.id == manager_id,
                UserModel.role == UserRoleENUM.MANAGER,
                UserModel.status == UserStatusENUM.ACTIVE,
            )
        )
        return (await self.session.scalar(stmt)) is not None

    async def get_by_is_not_closed(
        self, chat_id: int, *, for_update: bool = False
    ) -> ChatModel | None:
        stmt = select(self.model).where(
            self.model.id == chat_id,
            self.model.is_closed.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
