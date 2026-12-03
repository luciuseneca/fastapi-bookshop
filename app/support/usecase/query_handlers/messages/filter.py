from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_serializer

from app.support.db.sqlalchemy.repositories.chat_messages import ChatMsgSQLAlchemyRepository
from app.support.models import ChatMessageSender
from app.support.services.chat.order_help import restore_order_help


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


class ChatMessagesFilterQH:
    def __init__(self, message_repository: ChatMsgSQLAlchemyRepository):
        self.message_repository = message_repository

    async def get_customer_chat_history(self, user_id: int, *, active_chat_id: int | None = None):
        messages = await self.message_repository.get_list_by_chat_and_customer_id(user_id=user_id)
        history = []
        for message in messages:
            item = ChatMessageSchema.model_validate(message)
            if message.chat_id == active_chat_id and message.sender == ChatMessageSender.BOT:
                # The fixed bot prompts are stored as ordinary history entries.
                order_help = restore_order_help(message.content)
                if order_help is not None:
                    item.action = order_help.action()

            history.append(item.model_dump(exclude_none=True))

        return history
