from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class OtpPurpose(StrEnum):
    LOGIN = "login"
    REGISTER = "register"


@dataclass(frozen=True)
class OtpDTO:
    owner: str
    purpose: OtpPurpose
    code: str
    ttl: int
    session_id: UUID
