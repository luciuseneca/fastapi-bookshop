import jwt
from jwt.exceptions import PyJWTError

from app.user.exception.jwt.invalid import JwtInvalidERR, JwtInvalidFormatERR
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.core.config.base import get_settings
from app.user.services.infrastructure.jwt.keys import load_public_key

settings = get_settings()

def jwt_decode(token: str) -> CustomerAuthorizedDTO:
    if "." not in token:
        raise JwtInvalidFormatERR()
    
    jwt_token_payload = jwt.decode(
        token,
        load_public_key(),
        algorithms=[settings.jwt.algorithm],
    )
    
    return CustomerAuthorizedDTO(**jwt_token_payload)


def jwt_decode_refresh(token: str) -> CustomerAuthorizedDTO:
    try:
        payload = jwt_decode(token)
    except PyJWTError as exc:
        raise JwtInvalidERR() from exc

    if payload.type != settings.jwt.refresh_token_field:
        raise JwtInvalidERR()
    return payload
