from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal


SUPPORT_MESSAGE_MAX_CHARS = 1000


class OrderSupportTopic(StrEnum):
    RETURN = "return"
    CANCEL = "cancel"
    PAYMENT = "payment"
    DEFECT = "defect"


@dataclass(frozen=True)
class SupportOrderOption:
    id: int
    created_at: datetime


@dataclass(frozen=True)
class SupportOrderPage:
    orders: list[SupportOrderOption]
    next_before_id: int | None


@dataclass(frozen=True)
class CustomerHandoffResult:
    chat_id: int
    chat_status: Literal["queued", "assigned", "closed"]
    status_version: int
