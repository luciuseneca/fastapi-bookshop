from hashlib import sha256
from uuid import UUID, uuid4

from app.core.config.base import Settings
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.exception.otp import (
    OtpAttemptsLimitERR,
    OtpExpiredERR,
    OtpInvalidERR,
    OtpIssueLimitERR,
    OtpNotExpiredERR,
)
from app.user.services.infrastructure.otp.scripts import CANCEL_OTP, CREATE_OTP, VERIFY_OTP


class OtpAuthSession:
    def __init__(self, redis: RedisClient, settings: Settings):
        self.settings = settings.otp
        self.redis = redis
        self._prefix = f"{self.settings.key}v2:"

    def _get_session_key(self, session_id: UUID | str) -> str:
        return f"{self._prefix}session:{session_id}"

    def _get_owner_keys(self, owner: str, purpose: OtpPurpose) -> tuple[str, str]:
        digest = sha256(owner.lower().encode()).hexdigest()
        suffix = f"{purpose.value}:{digest}"
        return f"{self._prefix}active:{suffix}", f"{self._prefix}issued:{suffix}"

    async def get_by_owner(self, owner: str, purpose: OtpPurpose) -> OtpDTO | None:
        active_key, _ = self._get_owner_keys(owner, purpose)
        session_id = await self.redis.string.get(active_key)
        return await self.get(session_id) if session_id else None

    async def get(self, session_id: UUID | str) -> OtpDTO | None:
        session_key = self._get_session_key(session_id)
        data = await self.redis.hash.hgetall(session_key)
        if not data:
            return None

        return OtpDTO(
            owner=data["owner"],
            purpose=OtpPurpose(data["purpose"]),
            code=data["code"],
            ttl=await self.redis.key.ttl(session_key),
            session_id=UUID(str(session_id)),
        )

    async def create(self, otp: OtpDTO) -> None:
        active_key, issued_key = self._get_owner_keys(otp.owner, otp.purpose)
        result = await self.redis.eval(
            CREATE_OTP,
            keys=[self._get_session_key(otp.session_id), active_key, issued_key],
            args=[
                str(otp.session_id), otp.owner.lower(), otp.purpose.value, otp.code,
                otp.ttl, self.settings.issue_limit, self.settings.issue_window_seconds,
            ],
        )
        if result == "active":
            raise OtpNotExpiredERR()
        if result == "limited":
            raise OtpIssueLimitERR()
        if result != "created":
            raise RuntimeError("Could not create an OTP session")

    async def get_owner(self, session_id: UUID, purpose: OtpPurpose) -> str:
        owner, stored_purpose = await self.redis.hash.hmget(
            self._get_session_key(session_id), "owner", "purpose",
        )
        if not owner or stored_purpose != purpose.value:
            raise OtpExpiredERR()
        return owner

    async def verify_and_consume(
        self,
        session_id: UUID,
        owner: str,
        purpose: OtpPurpose,
        code: str,
    ) -> None:
        active_key, _ = self._get_owner_keys(owner, purpose)
        result = await self.redis.eval(
            VERIFY_OTP,
            keys=[self._get_session_key(session_id), active_key],
            args=[str(session_id), owner.lower(), purpose.value, code, self.settings.max_attempts],
        )
        if result == "expired":
            raise OtpExpiredERR()
        if result == "invalid":
            raise OtpInvalidERR()
        if result == "limited":
            raise OtpAttemptsLimitERR()
        if result != "verified":
            raise RuntimeError("Could not verify an OTP session")

    async def cancel(self, otp: OtpDTO) -> None:
        active_key, _ = self._get_owner_keys(otp.owner, otp.purpose)
        await self.redis.eval(
            CANCEL_OTP,
            keys=[self._get_session_key(otp.session_id), active_key],
            args=[str(otp.session_id)],
        )


def otp_generate_session_id() -> UUID:
    return uuid4()
