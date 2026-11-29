from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.jwt.access import JWTAccessTokenDTO
from app.user.dto.jwt.pair import JWTTokensDTO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.otp.invalid import OtpInvalidERR
from app.user.exception.otp import OtpExpiredERR
from app.user.exception.customer.exists import CustomerNotFoundERR
from app.user.services.infrastructure.otp.validate.code_is_invalid import is_invalid_otp_code
from app.user.services.domain.customer.validate.exists import is_customer_not_found
from app.user.services.domain.customer.validate.is_active import is_customer_active
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession
from app.core.config.base import Settings
from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER
from app.shared.service.infrastructure.base import is_exists
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.dto.otp.base import OtpDTO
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
        otp = await self._get_valid_otp(user_data)

        user = await is_exists(
            self.user_repository.get_by_email_and_active(email=otp.owner),
            CustomerNotFoundERR(),
        )
        user_id = str(user.id)

        await self.otp_auth_session.delete(otp)
        return await self._jwt_tokens(user_id)
        
    async def register_confirm(self, user_data: CustomerAuthConfirmREQT) -> JWTTokensDTO:
        otp = await self._get_valid_otp(user_data)
        user = await self.user_repository.get_by_email(email=otp.owner)
        
        if is_customer_not_found(user) or is_customer_active(user):
            raise CustomerNotFoundERR()

        customer_make_active(user)
        user.interests_onboarding_pending = True

        await self.user_repository.save(user)
        await self._transaction.commit()
        await self.otp_auth_session.delete(otp)

        user_id = str(user.id)
        return await self._jwt_tokens(user_id)
    
    async def _jwt_tokens(self, user_id: str) -> JWTTokensDTO:
        access_token_data = JWTAccessTokenDTO(
            sub=user_id,
            role=AUTHORIZED_CUSTOMER,
        )
        access_token = self.jwt_generator.access_token(token_data=access_token_data)

        refresh_token_data = JWTRefreshTokenDTO(sub=user_id)
        refresh_token = self.jwt_generator.refresh_token(token_data=refresh_token_data)
        refresh_token_payload = jwt_decode(refresh_token)

        await self.jwt_refresh_session.create(
            user_id=user_id,
            jti=refresh_token_payload.jti,
            ttl=jwt_refresh_session_time_conf(),
        )

        return JWTTokensDTO(
            access_token=access_token,
            refresh_token=refresh_token,
        )
    
    async def _get_valid_otp(self, user_data: CustomerAuthConfirmREQT) -> OtpDTO:
        otp = await is_exists(
            self.otp_auth_session.get(user_data.session_id), 
            OtpExpiredERR(),
        )

        if is_invalid_otp_code(otp, client_code=user_data.otp):
            raise OtpInvalidERR()
        return otp
