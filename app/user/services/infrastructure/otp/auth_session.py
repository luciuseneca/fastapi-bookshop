from hashlib import sha256
from uuid import UUID, uuid4

from app.core.config.base import Settings
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.dto.otp.base import OtpAttempt, OtpDTO, OtpPurpose
from app.user.exception.otp import (
    OtpAttemptsLimitERR,
    OtpExpiredERR,
    OtpInvalidERR,
    OtpIssueLimitERR,
    OtpNotExpiredERR,
)
from app.user.exception.otp.issuance import OtpIdempotencyConflictERR
from app.user.services.infrastructure.otp.scripts import (
    CANCEL_OTP, CREATE_OTP, PUBLISH_OTP, REGISTRATION_READY, VERIFY_OTP,
)

OTP_PUBLICATION_LEASE_SECONDS = 10


def _otp_owner(email: str) -> str:
    # Preserve the database address for legacy non-ASCII accounts.
    return email.lower() if email.isascii() else email


class OtpAuthSession:
    def __init__(self, redis: RedisClient, settings: Settings):
        self.settings = settings.otp
        self.redis = redis
        self._prefix = f"{self.settings.key}v2:"
        self._session_prefix = f"{self._prefix}session:"

    def _get_session_key(self, session_id: UUID | str) -> str:
        return f"{self._session_prefix}{session_id}"

    def _get_attempt_key(self, idempotency_key: UUID) -> str:
        return f"{self._prefix}attempt:{idempotency_key}"

    async def get_attempt_id(self, idempotency_key: UUID, fingerprint: str) -> UUID | None:
        key = self._get_attempt_key(idempotency_key)
        stored_fingerprint, session_id = await self.redis.hash.hmget(key, "fingerprint", "session_id")
        if not session_id:
            return None
        if stored_fingerprint != fingerprint:
            raise OtpIdempotencyConflictERR(retry_after=max(0, await self.redis.key.ttl(key)))
        return UUID(session_id)

    def _get_owner_keys(self, owner: str, purpose: OtpPurpose) -> tuple[str, str]:
        digest = sha256(_otp_owner(owner).encode()).hexdigest()
        suffix = f"{purpose.value}:{digest}"
        return f"{self._prefix}active:{suffix}", f"{self._prefix}issued:{suffix}"

    async def get_by_owner(self, owner: str, purpose: OtpPurpose) -> OtpDTO | None:
        active_key, _ = self._get_owner_keys(owner, purpose)
        session_id = await self.redis.string.get(active_key)
        return await self.get(session_id) if session_id else None

    async def get(self, session_id: UUID | str) -> OtpDTO | None:
        session_key = self._get_session_key(session_id)
        data = await self.redis.hash.hgetall(session_key)
        if not data or data.get("registration_pending") == "1":
            return None

        purpose = OtpPurpose(data["purpose"])
        active_key, _ = self._get_owner_keys(data["owner"], purpose)
        if await self.redis.string.get(active_key) != str(session_id):
            return None
        ttl = await self.redis.key.ttl(session_key)
        if ttl < 0:
            return None
        return OtpDTO(
            owner=data["owner"],
            purpose=purpose,
            code=data["code"],
            ttl=ttl,
            session_id=UUID(str(session_id)),
        )

    async def create(
        self,
        otp: OtpDTO,
        *,
        idempotency_key: UUID | None = None,
        fingerprint: str = "",
        registration_pending: bool = False,
    ) -> OtpAttempt:
        active_key, issued_key = self._get_owner_keys(otp.owner, otp.purpose)
        keys = [self._get_session_key(otp.session_id), active_key, issued_key]
        if idempotency_key:
            keys.append(self._get_attempt_key(idempotency_key))
        result, *details = await self.redis.eval(
            CREATE_OTP,
            keys=keys,
            args=[
                str(otp.session_id), _otp_owner(otp.owner), otp.purpose.value, otp.code,
                otp.ttl, self.settings.issue_limit, self.settings.issue_window_seconds,
                fingerprint, int(registration_pending), self._session_prefix,
            ],
        )
        if result == "active":
            raise OtpNotExpiredERR(retry_after=details[0])
        if result == "limited":
            raise OtpIssueLimitERR(retry_after=details[0])
        if result == "conflict":
            raise OtpIdempotencyConflictERR(retry_after=details[0])
        if result not in ("created", "existing"):
            raise RuntimeError("Could not create an OTP session")
        session_id, ttl, pending = details
        return OtpAttempt(UUID(session_id), ttl, registration_pending=pending == "1")

    async def mark_registration_ready(self, owner: str, session_id: UUID) -> bool:
        active_key, _ = self._get_owner_keys(owner, OtpPurpose.REGISTER)
        ready = await self.redis.eval(
            REGISTRATION_READY,
            keys=[self._get_session_key(session_id), active_key],
            args=[str(session_id)],
        )
        return bool(ready)

    async def claim_publication(self, session_id: UUID, token: UUID) -> tuple[str, int]:
        return await self._publication(session_id, token, "claim")

    async def finish_publication(self, session_id: UUID, token: UUID, queued: bool) -> int:
        _, ttl = await self._publication(session_id, token, "complete" if queued else "release")
        return ttl

    async def _publication(self, session_id: UUID, token: UUID, action: str) -> tuple[str, int]:
        status, ttl = await self.redis.eval(
            PUBLISH_OTP,
            keys=[self._get_session_key(session_id), f"{self._prefix}publish:{session_id}"],
            args=[action, str(token), OTP_PUBLICATION_LEASE_SECONDS],
        )
        return status, ttl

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
            args=[str(session_id), _otp_owner(owner), purpose.value, code, self.settings.max_attempts],
        )
        if result == "expired":
            raise OtpExpiredERR()
        if result == "invalid":
            raise OtpInvalidERR()
        if result == "limited":
            raise OtpAttemptsLimitERR()
        if result != "verified":
            raise RuntimeError("Could not verify an OTP session")

    async def cancel(self, otp: OtpDTO, idempotency_key: UUID | None = None) -> None:
        active_key, _ = self._get_owner_keys(otp.owner, otp.purpose)
        keys = [self._get_session_key(otp.session_id), active_key]
        if idempotency_key:
            keys.append(self._get_attempt_key(idempotency_key))
        await self.redis.eval(
            CANCEL_OTP,
            keys=keys,
            args=[str(otp.session_id)],
        )


def otp_generate_session_id() -> UUID:
    return uuid4()
