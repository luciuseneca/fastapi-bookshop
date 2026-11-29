from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CustomerInterestsREQT(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_ids: list[Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]] = Field(max_length=3)

    @field_validator("category_ids")
    @classmethod
    def validate_selection(cls, category_ids: list[int]) -> list[int]:
        if len(category_ids) == 1 or len(category_ids) != len(set(category_ids)):
            raise ValueError("Выберите 2–3 разных раздела или очистите выбор")
        return category_ids
