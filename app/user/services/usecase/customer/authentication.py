import asyncio
import hmac
import logging
from uuid import UUID, uuid4

from redis.exceptions import RedisError

from app.core.config.base import Settings
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.base import is_exists
from app.user.api.requests.customer.login import CustomerLoginREQT
from app.user.api.requests.customer.register import CustomerRegisterREQT
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.otp.base import OtpAttempt, OtpDTO, OtpPurpose
from app.user.exception.customer.exists import CustomerAlreadyExistsERR
from app.user.exception.customer.invalid_creds import CustomerInvalidCredentialsERR
from app.user.exception.otp.expire import OtpExpiredERR
from app.user.exception.otp.issuance import OtpDeliveryUnavailableERR
from app.user.services.domain.customer.update_creds import customer_update_credentials
from app.user.services.domain.customer.validate.exists import is_customer_found, is_customer_not_found
from app.user.services.domain.customer.validate.is_google import is_google_customer
from app.user.services.infrastructure.customer.check_password import (
    user_check_password_async,
    user_hash_password_async,
)
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession, otp_generate_session_id
from app.user.services.infrastructure.otp.generate import generate_otp
from app.user.services.infrastructure.taskiq.tasks.otp.send_otp_to_email import send_otp_email

logger = logging.getLogger(__name__)
OTP_PUBLISH_TIMEOUT = 5


class CustomerAuthenticationUC:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        user_repository: CustomerSQLAlchemyREPO,
        otp_auth_session: OtpAuthSession,
        settings: Settings,
    ):
        self._transaction = transaction
        self.user_repository = user_repository
        self.otp_auth_session = otp_auth_session
        self.settings = settings

    async def login(
        self, user_data: CustomerLoginREQT, idempotency_key: UUID | None = None,
    ) -> OtpAttempt:
        user = await is_exists(
            self.user_repository.get_by_email_and_active(email=user_data.email),
            CustomerInvalidCredentialsERR(),
        )

        if user.role == UserRoleENUM.MANAGER:
            raise CustomerInvalidCredentialsERR()

        if is_google_customer(user) or not await user_check_password_async(
            client_password=user_data.password,
            hashed_password=user.password,
        ):
            raise CustomerInvalidCredentialsERR()

        otp = self._new_otp(user_data.email, OtpPurpose.LOGIN)
        fingerprint = self._fingerprint(user_data, otp.purpose) if idempotency_key else ""
        attempt = await self._create_otp(otp, idempotency_key, fingerprint)
        return await self._queue_otp(attempt)

    async def register(
        self, user_data: CustomerRegisterREQT, idempotency_key: UUID | None = None,
    ) -> OtpAttempt:
        otp = self._new_otp(user_data.email, OtpPurpose.REGISTER)
        fingerprint = self._fingerprint(user_data, otp.purpose) if idempotency_key else ""
        async with self._transaction:
            await self.user_repository.lock_registration(user_data.email)
            user = await self.user_repository.get_by_email(email=user_data.email, for_update=True)
            if is_customer_found(user) and user.status != UserStatusENUM.PENDING_VERIFICATION:
                if idempotency_key:
                    try:
                        session_id = await self.otp_auth_session.get_attempt_id(idempotency_key, fingerprint)
                    except RedisError:
                        raise OtpDeliveryUnavailableERR() from None
                    if session_id:
                        return OtpAttempt(session_id, expires_in=0)
                raise CustomerAlreadyExistsERR()

            attempt = await self._create_otp(otp, idempotency_key, fingerprint)
            if attempt.registration_pending:
                try:
                    await self._save_pending_customer(user, user_data)
                except (Exception, asyncio.CancelledError):
                    if attempt.session_id == otp.session_id:
                        await self._cancel_otp(otp, idempotency_key)
                    raise

        # A retry with the same request can finish this step after an uncertain commit.
        if attempt.registration_pending:
            try:
                ready = await self.otp_auth_session.mark_registration_ready(otp.owner, attempt.session_id)
            except RedisError:
                raise OtpDeliveryUnavailableERR() from None
            if not ready:
                raise OtpExpiredERR()
        return await self._queue_otp(attempt)

    async def _save_pending_customer(
        self, user: UserModel | None, user_data: CustomerRegisterREQT,
    ) -> None:
        hashed_password = await user_hash_password_async(user_data.password)
        if is_customer_not_found(user):
            user = UserModel(
                email=user_data.email,
                username=user_data.username,
                password=hashed_password,
                role=UserRoleENUM.CUSTOMER,
                status=UserStatusENUM.PENDING_VERIFICATION,
            )
        else:
            customer_update_credentials(
                user=user,
                password=hashed_password,
                username=user_data.username,
                user_role=UserRoleENUM.CUSTOMER,
            )
        await self.user_repository.save(user)

    def _new_otp(self, email: str, purpose: OtpPurpose) -> OtpDTO:
        return OtpDTO(
            owner=email,
            purpose=purpose,
            code=generate_otp(self.settings.otp.length),
            session_id=otp_generate_session_id(),
            ttl=self.settings.otp.ttl,
        )

    def _fingerprint(self, user_data: CustomerLoginREQT | CustomerRegisterREQT, purpose: OtpPurpose) -> str:
        return hmac.digest(
            self.settings.app.secret_key.encode(),
            f"otp:{purpose.value}:{user_data.model_dump_json()}".encode(),
            "sha256",
        ).hex()

    async def _create_otp(
        self, otp: OtpDTO, idempotency_key: UUID | None, fingerprint: str,
    ) -> OtpAttempt:
        try:
            return await self.otp_auth_session.create(
                otp,
                idempotency_key=idempotency_key,
                fingerprint=fingerprint,
                registration_pending=otp.purpose == OtpPurpose.REGISTER,
            )
        except RedisError:
            raise OtpDeliveryUnavailableERR() from None

    async def _queue_otp(self, attempt: OtpAttempt) -> OtpAttempt:
        session_id = attempt.session_id
        token = uuid4()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + OTP_PUBLISH_TIMEOUT
        try:
            state, ttl = await self.otp_auth_session.claim_publication(session_id, token)
            while state == "pending" and loop.time() < deadline:
                await asyncio.sleep(0.25)
                state, ttl = await self.otp_auth_session.claim_publication(session_id, token)
            if state == "done":
                return OtpAttempt(session_id, ttl)
            if state != "claimed":
                raise OtpDeliveryUnavailableERR()
        except RedisError:
            raise OtpDeliveryUnavailableERR() from None

        try:
            async with asyncio.timeout(OTP_PUBLISH_TIMEOUT):
                await send_otp_email.kiq(str(session_id))
        except asyncio.CancelledError:
            await self._release_publication(session_id, token)
            raise
        except Exception:
            await self._release_publication(session_id, token)
            raise OtpDeliveryUnavailableERR() from None

        try:
            ttl = await self.otp_auth_session.finish_publication(session_id, token, queued=True)
        except RedisError:
            raise OtpDeliveryUnavailableERR() from None
        return OtpAttempt(session_id, ttl)

    async def _release_publication(self, session_id: UUID, token: UUID) -> None:
        try:
            await self.otp_auth_session.finish_publication(session_id, token, queued=False)
        except RedisError:
            logger.warning("Could not release the OTP publication lease")

    async def _cancel_otp(self, otp: OtpDTO, idempotency_key: UUID | None) -> None:
        try:
            await self.otp_auth_session.cancel(otp, idempotency_key)
        except Exception:
            logger.warning("Could not cancel the OTP session before expiry")
