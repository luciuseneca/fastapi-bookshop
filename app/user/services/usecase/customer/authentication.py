import uuid
from app.user.services.infrastructure.otp.generate import generate_otp
from app.user.services.infrastructure.otp.validate.exist import is_otp_not_expired
from app.user.services.domain.customer.validate.is_google import is_google_customer
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession, otp_generate_session_id
from app.user.services.infrastructure.customer.check_password import user_hash_password, user_check_password
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.exception.otp.expire import OtpNotExpiredERR
from app.user.exception.customer.exists import CustomerAlreadyExistsERR
from app.user.exception.customer.invalid_creds import CustomerInvalidCredentialsERR
from app.user.services.infrastructure.taskiq.tasks.otp.send_otp_to_email import send_otp_email
from app.user.services.domain.customer.validate.exists import is_customer_found, is_customer_not_found
from app.user.services.domain.customer.validate.is_active import is_customer_active
from app.user.services.domain.customer.update_creds import customer_update_credentials
from app.core.config.base import Settings
from app.user.api.requests.customer.login import CustomerLoginREQT
from app.user.api.requests.customer.register import CustomerRegisterREQT
from app.user.db.postgres.models import UserModel, UserRoleENUM
from app.user.dto.otp.base import OtpDTO
from app.shared.service.infrastructure.base import is_exists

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
        
    async def login(self, user_data: CustomerLoginREQT) -> uuid.UUID:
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
        
        otp = await self.otp_auth_session.get_by_owner(owner=user_data.email)
        
        if is_otp_not_expired(otp):
            raise OtpNotExpiredERR()
        
        otp_session_id = otp_generate_session_id()
        new_otp = OtpDTO(
            owner=user_data.email,
            code=generate_otp(),
            session_id=otp_session_id,
            ttl=self.settings.otp.ttl,
        )
        await self.otp_auth_session.create(new_otp)
        
        await send_otp_email.kiq(user_data.email, new_otp.code)
        return otp_session_id

    async def register(
        self,
        user_data: CustomerRegisterREQT,
    ) -> uuid.UUID:
        user = await self.user_repository.get_by_email(email=user_data.email)
        user_role = UserRoleENUM.CUSTOMER

        if is_customer_found(user) and is_customer_active(user):
            raise CustomerAlreadyExistsERR()
        
        otp = await self.otp_auth_session.get_by_owner(owner=user_data.email)
        
        if is_otp_not_expired(otp):
            raise OtpNotExpiredERR()

        if is_customer_not_found(user):
            user = UserModel(
                email=user_data.email,
                username=user_data.username,
                password=user_hash_password(user_data.password),
                role=user_role,
                is_active=False,
            )
        else:
            customer_update_credentials(
                user=user,
                password=user_hash_password(user_data.password),
                username=user_data.username,
                user_role=user_role,
            )

        await self.user_repository.save(user)
        await self._transaction.commit()

        otp_session_id = otp_generate_session_id()
        new_otp = OtpDTO(
            owner=user_data.email,
            code=generate_otp(),
            session_id=otp_session_id,
            ttl=self.settings.otp.ttl,
        )
        await self.otp_auth_session.create(new_otp)
        
        await send_otp_email.kiq(user_data.email, new_otp.code)
        return otp_session_id