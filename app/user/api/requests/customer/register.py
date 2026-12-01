from email_validator import EmailNotValidError, validate_email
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
        # The SMTP transport sends to ASCII envelope addresses.
        if not email.isascii():
            raise CustomerInvalidEmailERR()
        email = email.lower()
        try:
            address = validate_email(email, check_deliverability=False, allow_smtputf8=False)
        except EmailNotValidError:
            raise CustomerInvalidEmailERR() from None

        if 3 <= len(address.local_part) <= 50:
            return email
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
