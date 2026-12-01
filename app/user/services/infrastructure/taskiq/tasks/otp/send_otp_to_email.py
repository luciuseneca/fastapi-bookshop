import logging
from asyncio import to_thread
from uuid import UUID, uuid4

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.config.base import Settings, get_settings
from app.core.config.user.otp.email.body import get_email_otp_body_conf
from app.core.config.user.otp.email.subject import OTP_EMAIL_SUBJECT_CONF
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.smtp.send_email import (
    EmailDeliveryError,
    TemporaryEmailDeliveryError,
    send_letter_to_email,
)
from app.shared.service.infrastructure.taskiq.broker import taskiq_broker
from app.user.dto.otp.base import OtpPurpose
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession

logger = logging.getLogger(__name__)
DELIVERY_LEASE_SECONDS = 90
FINISH_DELIVERY = """
if redis.call("GET", KEYS[1]) ~= ARGV[1] then
    return 0
end
if ARGV[2] == "" then
    return redis.call("DEL", KEYS[1])
end
return redis.call("SET", KEYS[1], ARGV[2], "EX", ARGV[3])
"""


@taskiq_broker.task(max_retries=4)
async def send_otp_email(session_id: str, legacy_otp: str | None = None) -> None:
    from app.shared.service.infrastructure.dishka.base import get_container

    container = get_container()
    try:
        async with container() as request_container:
            otp_sessions = await request_container.get(OtpAuthSession)
            redis = await request_container.get(RedisClient)
            if legacy_otp is None:
                active_session_id = UUID(session_id)
            else:
                # Older messages contained the recipient and code instead of a session ID.
                active_session_id = await _find_legacy_session(otp_sessions, session_id, legacy_otp)
            if active_session_id is not None:
                await _deliver_otp(active_session_id, otp_sessions, redis, get_settings())
    except (RedisConnectionError, RedisTimeoutError):
        raise TemporaryEmailDeliveryError("OTP delivery state is temporarily unavailable") from None


async def _find_legacy_session(otp_sessions: OtpAuthSession, owner: str, code: str) -> UUID | None:
    for purpose in OtpPurpose:
        otp = await otp_sessions.get_by_owner(owner, purpose)
        if otp is not None and otp.code == code:
            return otp.session_id
    return None


async def _deliver_otp(
    session_id: UUID,
    otp_sessions: OtpAuthSession,
    redis: RedisClient,
    settings: Settings,
) -> None:
    key = f"{settings.otp.key}v2:delivery:{session_id}"
    lease = str(uuid4())
    if not await redis.string.add(key, lease, ex=DELIVERY_LEASE_SECONDS, nx=True):
        if await redis.string.get(key) in {"sent", "failed"}:
            return
        raise TemporaryEmailDeliveryError("OTP delivery is already in progress")

    ttl = settings.otp.ttl
    try:
        otp = await otp_sessions.get(session_id)
        if otp is None or otp.ttl <= 0:
            await redis.eval(FINISH_DELIVERY, keys=[key], args=[lease, "", ttl])
            return

        await to_thread(
            send_letter_to_email,
            body=get_email_otp_body_conf(otp=otp.code, settings=settings),
            subject=OTP_EMAIL_SUBJECT_CONF,
            send_from=settings.smtp.default_email,
            send_to=otp.owner,
        )
    except (TemporaryEmailDeliveryError, RedisConnectionError, RedisTimeoutError):
        try:
            await redis.eval(FINISH_DELIVERY, keys=[key], args=[lease, "", ttl])
        except RedisError:
            logger.warning("Could not release the OTP delivery lease")
        raise
    except EmailDeliveryError:
        try:
            await redis.eval(FINISH_DELIVERY, keys=[key], args=[lease, "failed", ttl])
        except RedisError:
            logger.warning("Could not record the permanent OTP delivery failure")
        raise

    await redis.eval(FINISH_DELIVERY, keys=[key], args=[lease, "sent", ttl])
