import logging
from asyncio import CancelledError
from uuid import UUID

from app.core.config.base import Settings
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.service.infrastructure.base import is_exists
from app.user.api.requests.customer.login import CustomerLoginREQT
from app.user.api.requests.customer.register import CustomerRegisterREQT
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.exception.customer.exists import CustomerAlreadyExistsERR
from app.user.exception.customer.invalid_creds import CustomerInvalidCredentialsERR
from app.user.services.domain.customer.update_creds import customer_update_credentials
from app.user.services.domain.customer.validate.exists import is_customer_found, is_customer_not_found
from app.user.services.domain.customer.validate.is_google import is_google_customer
from app.user.services.infrastructure.customer.check_password import user_check_password, user_hash_password
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession, otp_generate_session_id
from app.user.services.infrastructure.otp.generate import generate_otp
from app.user.services.infrastructure.taskiq.tasks.otp.send_otp_to_email import send_otp_email

logger = logging.getLogger(__name__)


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

    async def login(self, user_data: CustomerLoginREQT) -> UUID:
        user = await is_exists(
            self.user_repository.get_by_email_and_active(email=user_data.email),
            CustomerInvalidCredentialsERR(),
        )

        if user.role == UserRoleENUM.MANAGER:
            raise CustomerInvalidCredentialsERR()

        if is_google_customer(user) or not user_check_password(
            client_password=user_data.password,
            hashed_password=user.password,
        ):
            raise CustomerInvalidCredentialsERR()

        otp = await self._create_otp(user_data.email, OtpPurpose.LOGIN)
        return await self._send_otp(otp)

    async def register(self, user_data: CustomerRegisterREQT) -> UUID:
        otp = None
        try:
            async with self._transaction:
                await self.user_repository.lock_registration(user_data.email)
                user = await self.user_repository.get_by_email(
                    email=user_data.email, for_update=True,
                )
                if (
                    is_customer_found(user)
                    and user.status != UserStatusENUM.PENDING_VERIFICATION
                ):
                    raise CustomerAlreadyExistsERR()

                otp = await self._create_otp(user_data.email, OtpPurpose.REGISTER)
                hashed_password = user_hash_password(user_data.password)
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
        except (Exception, CancelledError):
            if otp is not None:
                await self._cancel_otp(otp)
            raise

        return await self._send_otp(otp)

    async def _create_otp(self, email: str, purpose: OtpPurpose) -> OtpDTO:
        otp = OtpDTO(
            owner=email,
            purpose=purpose,
            code=generate_otp(self.settings.otp.length),
            session_id=otp_generate_session_id(),
            ttl=self.settings.otp.ttl,
        )
        await self.otp_auth_session.create(otp)
        return otp

    async def _send_otp(self, otp: OtpDTO) -> UUID:
        try:
            await send_otp_email.kiq(otp.owner, otp.code)
        except (Exception, CancelledError):
            await self._cancel_otp(otp)
            raise
        return otp.session_id

    async def _cancel_otp(self, otp: OtpDTO) -> None:
        try:
            await self.otp_auth_session.cancel(otp)
        except Exception:
            logger.warning("Could not cancel the OTP session before expiry")
