from typing import Annotated

from pydantic import BaseModel, EmailStr, Field


class CustomerOauthREQT(BaseModel):
    email: EmailStr
    oauth_id: Annotated[str, Field(min_length=1, max_length=255)]
    hosted_domain: str | None = None
