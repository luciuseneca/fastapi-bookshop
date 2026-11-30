from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.db.postgres.models import OAuthProviderENUM, UserModel, UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.customer.not_active import CustomerNotActiveERR
from app.user.exception.customer.oauth import OAuthProviderMismatchERR, GoogleAccountSecurityERR
from app.user.services.domain.customer.validate.is_google import is_google_customer, is_invalid_google_account
from app.user.services.domain.customer.validate.is_active import is_customer_active
from app.user.services.domain.customer.make_oauth import customer_make_is_google
from app.user.services.domain.customer.validate.is_oauth import is_not_oauth_customer
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession
from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

class CustomerGoogleAuthorizationUC:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        user_repository: CustomerSQLAlchemyREPO,
        jwt_generator: JWTGenerator,
        jwt_refresh_session: JWTRefreshAuthSession,
    ):
        self._transaction = transaction
        self.user_repository = user_repository
        self.jwt_generator = jwt_generator
        self.jwt_refresh_session = jwt_refresh_session
        
    async def authorize(self, user_data: CustomerOauthREQT) -> str:
        async with self._transaction:
            await self.user_repository.lock_registration(user_data.email)
            user = await self.user_repository.get_by_email(user_data.email, for_update=True)
            if user is None:
                user = await self.user_repository.save(UserModel(
                    email=user_data.email,
                    username=user_data.username,
                    oauth_provider=OAuthProviderENUM.GOOGLE,
                    oauth_id=user_data.oauth_id,
                    status=UserStatusENUM.ACTIVE,
                    interests_onboarding_pending=True,
                ))
            else:
                self._link_google(user, user_data.oauth_id)

            user_id = str(user.id)
        
        refresh_token_data = JWTRefreshTokenDTO(sub=user_id)
        refresh_token = self.jwt_generator.refresh_token(token_data=refresh_token_data)
        refresh_token_payload = jwt_decode(refresh_token)

        await self.jwt_refresh_session.create(
            user_id=user_id,
            jti=refresh_token_payload.jti,
            ttl=jwt_refresh_session_time_conf(),
        )

        return refresh_token

    def _link_google(self, user: UserModel, oauth_id: str) -> None:
        if not is_customer_active(user):
            raise CustomerNotActiveERR()

        if is_google_customer(user):
            if is_invalid_google_account(user=user, oauth_id=oauth_id):
                raise GoogleAccountSecurityERR()
        elif is_not_oauth_customer(user):
            customer_make_is_google(user=user, oauth_id=oauth_id)
        else:
            raise OAuthProviderMismatchERR()
