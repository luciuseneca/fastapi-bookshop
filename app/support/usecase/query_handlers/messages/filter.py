from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_serializer

from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.models import ChatMessageSender
from app.support.services.chat.order_help import restore_order_help


CHAT_MESSAGES_PAGE_SIZE = 50


class ChatMessageSchema(BaseModel):
    id: int
    sender: str
    content: str
    created_at: datetime
    action: dict[str, str] | None = None

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        return value.isoformat()


class CustomerChatMessagePage(BaseModel):
    messages: list[ChatMessageSchema]
    next_before_id: int | None


class ChatMessagesFilterQH:
    def __init__(self, message_repository: ChatMsgSQLAlchemyRepository):
        self.message_repository = message_repository

    async def get_customer_chat_messages(
        self, user_id: int, chat_id: int, *, before_id: int | None = None, allow_actions: bool,
    ) -> CustomerChatMessagePage:
        rows = await self.message_repository.get_customer_messages(
            user_id, chat_id, before_id=before_id, limit=CHAT_MESSAGES_PAGE_SIZE + 1,
        )
        messages = []
        for message in reversed(rows[:CHAT_MESSAGES_PAGE_SIZE]):
            item = ChatMessageSchema.model_validate(message)
            if allow_actions and message.sender == ChatMessageSender.BOT:
                # The fixed bot prompts are stored as ordinary history entries.
                order_help = restore_order_help(message.content)
                if order_help is not None:
                    item.action = order_help.action()

            messages.append(item)

        return CustomerChatMessagePage(
            messages=messages,
            next_before_id=messages[0].id if len(rows) > CHAT_MESSAGES_PAGE_SIZE else None,
        )
