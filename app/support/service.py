from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.user.db.postgres.models import UserModel, UserRoleENUM
from app.support.api.responses.templates import ReplyTemplateCreate, ReplyTemplateUpdate
from app.support.models import (
    ChatMessageModel,
    ChatModel,
    ReplyTemplateModel,
)


class ManagerChatService:

    @staticmethod
    async def get_chats(
        db: AsyncSession,
        manager: UserModel,
        status_filter: str,
    ) -> list[ChatModel]:
        if manager.role != UserRoleENUM.MANAGER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden",
            )

        query = select(ChatModel)

        if status_filter == "queue":
            query = query.where(
                ChatModel.manager_id.is_(None),
                ChatModel.is_closed.is_(False),
                ChatModel.queued_at.is_not(None),
            ).order_by(ChatModel.queued_at.asc(), ChatModel.id.asc())

        elif status_filter == "active":
            query = query.where(
                ChatModel.manager_id == manager.id,
                ChatModel.is_closed.is_(False),
            )

        elif status_filter == "closed":
            query = query.where(
                ChatModel.is_closed.is_(True),
                or_(
                    ChatModel.manager_id == manager.id,
                    and_(ChatModel.manager_id.is_(None), ChatModel.queued_at.is_not(None)),
                ),
            )

        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid status filter",
            )

        if status_filter != "queue":
            query = query.order_by(ChatModel.last_message_at.desc())

        result = await db.scalars(query)
        return result.all()

    @staticmethod
    async def get_chat_history(
        db: AsyncSession,
        manager: UserModel,
        chat_id: int,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChatMessageModel]:
        if manager.role != UserRoleENUM.MANAGER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden",
            )

        chat = await db.get(ChatModel, chat_id, with_for_update={"read": True})

        if not chat:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Chat not found",
            )

        if chat.manager_id not in (None, manager.id) or (
            chat.manager_id is None and chat.queued_at is None
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not your chat",
            )

        query = (
            select(ChatMessageModel)
            .where(ChatMessageModel.chat_id == chat_id)
            .order_by(ChatMessageModel.created_at.asc(), ChatMessageModel.id.asc())
            .limit(limit)
            .offset(offset)
        )

        result = await db.scalars(query)
        return result.all()


class ManagerReplyTemplateService:
    """Шаблоны быстрых ответов: общие для всех менеджеров поддержки."""

    @staticmethod
    def _ensure_manager(manager: UserModel) -> None:
        if manager.role != UserRoleENUM.MANAGER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden",
            )

    @staticmethod
    async def _get_template_or_error(
        db: AsyncSession,
        template_id: int,
    ) -> ReplyTemplateModel:
        template = await db.get(ReplyTemplateModel, template_id)

        if not template:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Template not found",
            )

        return template

    @staticmethod
    async def get_templates(
        db: AsyncSession,
        manager: UserModel,
    ) -> list[ReplyTemplateModel]:
        ManagerReplyTemplateService._ensure_manager(manager)

        result = await db.scalars(
            select(ReplyTemplateModel).order_by(ReplyTemplateModel.title.asc())
        )
        return result.all()

    @staticmethod
    async def create_template(
        db: AsyncSession,
        manager: UserModel,
        data: ReplyTemplateCreate,
    ) -> ReplyTemplateModel:
        ManagerReplyTemplateService._ensure_manager(manager)

        template = ReplyTemplateModel(title=data.title, content=data.content)
        db.add(template)

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Template with this title already exists",
            )

        await db.refresh(template)
        return template

    @staticmethod
    async def update_template(
        db: AsyncSession,
        manager: UserModel,
        template_id: int,
        data: ReplyTemplateUpdate,
    ) -> ReplyTemplateModel:
        ManagerReplyTemplateService._ensure_manager(manager)

        template = await ManagerReplyTemplateService._get_template_or_error(db, template_id)

        for field, value in data.model_dump(exclude_unset=True, exclude_none=True).items():
            setattr(template, field, value)

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Template with this title already exists",
            )

        await db.refresh(template)
        return template

    @staticmethod
    async def delete_template(
        db: AsyncSession,
        manager: UserModel,
        template_id: int,
    ) -> None:
        ManagerReplyTemplateService._ensure_manager(manager)

        template = await ManagerReplyTemplateService._get_template_or_error(db, template_id)

        await db.delete(template)
        await db.commit()
