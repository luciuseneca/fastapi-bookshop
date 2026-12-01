from pydantic import (
    BaseModel,
    field_validator,
)
from app.user.exception.customer import (
    CustomerInvalidEmailERR,
    CustomerInvalidNameERR,
    CustomerInvalidPasswordERR,
)

from app.user.services.domain.customer.validate.password import is_valid_customer_password


class CustomerRegisterREQT(BaseModel):
    email: str
    username: str
    password: str
    
    @field_validator("email")
    @classmethod
    def check_email(cls, email: str) -> str:
        local_part = email.split('@')[0]
        
        if 3 <= len(local_part) <= 50:
            return email.lower()
        raise CustomerInvalidEmailERR()

    @field_validator("username")
    @classmethod
    def check_username(cls, username: str) -> str:
        if 3 <= len(username) <= 20:
            return username
        raise CustomerInvalidNameERR()

    @field_validator("password")
    @classmethod
    def check_password(cls, password: str) -> str:
        if is_valid_customer_password(password):
            return password
        raise CustomerInvalidPasswordERR()
