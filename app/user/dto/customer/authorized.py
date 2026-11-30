from dataclasses import dataclass

@dataclass(frozen=True)
class CustomerAuthorizedDTO:
    type: str
    jti: str
    exp: int
    iat: int
    sub: int
    role: str | None = None
    session_id: str | None = None
