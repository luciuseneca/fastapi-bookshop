from jwt.exceptions import ExpiredSignatureError, PyJWTError
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.user.exception.jwt.expire import JwtExpiredERR
from app.user.exception.jwt.invalid import JwtInvalidERR, JwtTypeInvalidERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.core.config.base import get_settings

def is_valid_jwt_access_token(token: str) -> CustomerAuthorizedDTO:
    settings = get_settings()

    try:
        acces_token_payload = jwt_decode(token)
    except ExpiredSignatureError as exc:
        # Preserve the HTTP status used for expired access tokens.
        raise JwtExpiredERR(code=403) from exc
    except PyJWTError as exc:
        raise JwtInvalidERR() from exc

    if acces_token_payload.type != settings.jwt.access_token_field:
        raise JwtTypeInvalidERR()
    return acces_token_payload
