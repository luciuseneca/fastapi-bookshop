from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.jwt.access import JWTAccessTokenDTO
from app.user.dto.jwt.pair import JWTTokensDTO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.customer.exists import CustomerNotFoundERR
from app.user.exception.customer.registration import RegistrationConfirmedSignInERR
from app.user.services.domain.customer.validate.exists import is_customer_not_found
from app.user.services.infrastructure.jwt.refresh_session import (
    JWTRefreshAuthSession,
    RefreshSessionCreationError,
)
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession
from app.core.config.base import Settings
from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER
from app.shared.service.infrastructure.base import is_exists
from app.user.dto.otp.base import OtpPurpose
from app.user.services.domain.customer.activate import customer_make_active
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

class CustomerAuthorizationUC:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        user_repository: CustomerSQLAlchemyREPO,
        otp_auth_session: OtpAuthSession,
        jwt_refresh_session: JWTRefreshAuthSession,
        jwt_generator: JWTGenerator,
        settings: Settings,
    ):
        self._transaction = transaction
        self.user_repository = user_repository
        self.otp_auth_session = otp_auth_session
        self.jwt_refresh_session = jwt_refresh_session
        self.jwt_generator = jwt_generator
        self.settings = settings
        
    async def login_confirm(self, user_data: CustomerAuthConfirmREQT) -> JWTTokensDTO:
        purpose = OtpPurpose.LOGIN
        owner = await self.otp_auth_session.get_owner(user_data.session_id, purpose)
        await self.otp_auth_session.verify_and_consume(
            user_data.session_id, owner, purpose, user_data.otp,
        )

        user = await is_exists(
            self.user_repository.get_by_email_and_active(email=owner),
            CustomerNotFoundERR(),
        )
        return await self._jwt_tokens(str(user.id))

    async def register_confirm(self, user_data: CustomerAuthConfirmREQT) -> JWTTokensDTO:
        purpose = OtpPurpose.REGISTER
        owner = await self.otp_auth_session.get_owner(user_data.session_id, purpose)
        async with self._transaction:
            await self.user_repository.lock_registration(owner)
            user = await self.user_repository.get_by_email(email=owner, for_update=True)
            await self.otp_auth_session.verify_and_consume(
                user_data.session_id, owner, purpose, user_data.otp,
            )
            if is_customer_not_found(user):
                raise CustomerNotFoundERR()

            customer_make_active(user)
            user.interests_onboarding_pending = True
            await self.user_repository.save(user)
            user_id = str(user.id)

        try:
            return await self._jwt_tokens(user_id)
        except RefreshSessionCreationError as exc:
            raise RegistrationConfirmedSignInERR() from exc

    async def _jwt_tokens(self, user_id: str) -> JWTTokensDTO:
        access_token_data = JWTAccessTokenDTO(
            sub=user_id,
            role=AUTHORIZED_CUSTOMER,
        )
        access_token = self.jwt_generator.access_token(token_data=access_token_data)

        refresh_token_data = JWTRefreshTokenDTO(sub=user_id)
        refresh_token = self.jwt_generator.refresh_token(token_data=refresh_token_data)

        await self.jwt_refresh_session.create(
            user_id=user_id,
            session_id=refresh_token_data.session_id,
            jti=refresh_token_data.jti,
            ttl=jwt_refresh_session_time_conf(),
        )

        return JWTTokensDTO(
            access_token=access_token,
            refresh_token=refresh_token,
        )
