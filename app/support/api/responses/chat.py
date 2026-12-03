from datetime import datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, ConfigDict, computed_field

from app.support.models import ChatMessageSender, EscalationReason

# --- Схемы для Сообщений ---

class ChatMessageBase(BaseModel):
    content: str
    sender: ChatMessageSender

class ChatMessageCreate(ChatMessageBase):
    pass

class ChatMessageRead(ChatMessageBase):
    id: int
    chat_id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

# --- Схемы для Чата ---

class ChatBase(BaseModel):
    user_id: int
    manager_id: Optional[int] = None
    is_closed: bool = False
    escalation_reason: Optional[EscalationReason] = None

class ChatCreate(BaseModel):
    user_id: int

class ChatUpdate(BaseModel):
    manager_id: Optional[int] = None
    is_closed: Optional[bool] = None
    escalation_reason: Optional[EscalationReason] = None
    closed_at: Optional[datetime] = None

class ChatRead(ChatBase):
    id: int
    closed_at: Optional[datetime] = None
    queued_at: Optional[datetime] = None
    queue_topic: Optional[str] = None
    status_version: int = 0
    last_message_at: datetime
    created_at: datetime
    updated_at: datetime
    
    # Если нужно сразу отдавать список сообщений
    # messages: List[ChatMessageRead] = []

    model_config = ConfigDict(from_attributes=True)

    @computed_field
    @property
    def support_status(self) -> Literal["bot", "queued", "assigned", "closed"]:
        if self.is_closed:
            return "closed"
        if self.manager_id is not None:
            return "assigned"
        if self.queued_at is not None:
            return "queued"
        return "bot"

# --- Схема с вложенными данными (Full) ---

class ChatFull(ChatRead):
    messages: List[ChatMessageRead]
    # Можно добавить краткую инфу о пользователе, если есть CustomerRead схема
    # user: Optional[CustomerRead] = None
