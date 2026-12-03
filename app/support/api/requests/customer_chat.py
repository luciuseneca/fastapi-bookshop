from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.support.dto.customer_chat import OrderSupportTopic, SUPPORT_MESSAGE_MAX_CHARS


class CustomerHandoffRequest(BaseModel):
    order_id: int | None = Field(default=None, gt=0, le=2**31 - 1)
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SUPPORT_MESSAGE_MAX_CHARS),
    ]
    request_id: UUID | None = None
    topic: OrderSupportTopic | None = None

    @model_validator(mode="after")
    def require_order_for_topic(self) -> Self:
        if self.topic is not None and self.order_id is None:
            raise ValueError("Для темы обращения выберите заказ.")
        return self
