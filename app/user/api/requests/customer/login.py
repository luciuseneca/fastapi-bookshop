from pydantic import BaseModel, field_validator
from app.user.exception.customer.invalid_creds import CustomerInvalidEmailERR, CustomerInvalidPasswordERR

from app.user.services.domain.customer.validate.password import is_valid_customer_password


class CustomerLoginREQT(BaseModel):
    email: str
    password: str
    
    @field_validator('email')
    @classmethod
    def check_email(cls, email: str) -> str:
        local_part = email.split('@')[0]
        
        if 3 <= len(local_part) <= 50:
            return email.lower() if email.isascii() else email
        raise CustomerInvalidEmailERR()
    
    @field_validator("password")
    @classmethod
    def check_password(cls, password: str) -> str:
        if is_valid_customer_password(password):
            return password
        raise CustomerInvalidPasswordERR()
