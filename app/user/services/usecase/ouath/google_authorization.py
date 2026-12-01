from uuid import uuid4

from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.db.postgres.models import OAuthProviderENUM, UserModel, UserRoleENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.customer.not_active import CustomerNotActiveERR
from app.user.exception.customer.oauth import GoogleAccountSecurityERR, OAuthProviderMismatchERR
from app.user.services.domain.customer.make_oauth import customer_make_is_google
from app.user.services.domain.customer.validate.is_active import is_customer_active
from app.user.services.domain.customer.validate.is_google import is_google_customer, is_invalid_google_account
from app.user.services.domain.customer.validate.is_oauth import is_not_oauth_customer
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession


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
            user_id = str(await self._resolve_customer(user_data))

        refresh_token_data = JWTRefreshTokenDTO(sub=user_id)
        refresh_token = self.jwt_generator.refresh_token(token_data=refresh_token_data)

        await self.jwt_refresh_session.create(
            user_id=user_id,
            session_id=refresh_token_data.session_id,
            jti=refresh_token_data.jti,
            ttl=jwt_refresh_session_time_conf(),
        )

        return refresh_token

    async def _resolve_customer(self, user_data: CustomerOauthREQT) -> int:
        provider = OAuthProviderENUM.GOOGLE
        subject = user_data.oauth_id

        await self.user_repository.lock_oauth_identity(provider, subject)
        user = await self.user_repository.get_by_oauth_identity(provider, subject)
        if user is not None:
            return self._active_customer_id(user)

        await self.user_repository.lock_registration(user_data.email)

        # A writer outside these locks may insert an account or take the generated username.
        for _ in range(2):
            user = await self.user_repository.get_by_email(user_data.email, for_update=True)
            if user is not None:
                user_id = self._active_customer_id(user)
                self._link_google(user, user_data)
                return user_id

            user_id = await self.user_repository.create_oauth_customer(
                email=user_data.email,
                username=f"google_{uuid4().hex}",
                provider=provider,
                subject=subject,
            )
            if user_id is not None:
                return user_id

            user = await self.user_repository.get_by_oauth_identity(provider, subject)
            if user is not None:
                return self._active_customer_id(user)

        raise GoogleAccountSecurityERR()

    @staticmethod
    def _active_customer_id(user: UserModel) -> int:
        if user.role != UserRoleENUM.CUSTOMER:
            raise GoogleAccountSecurityERR()
        if not is_customer_active(user):
            raise CustomerNotActiveERR()
        return user.id

    @staticmethod
    def _link_google(user: UserModel, user_data: CustomerOauthREQT) -> None:
        if is_google_customer(user):
            if is_invalid_google_account(user=user, oauth_id=user_data.oauth_id):
                raise GoogleAccountSecurityERR()
        elif is_not_oauth_customer(user):
            email_domain = user_data.email.rpartition("@")[2].lower()
            # Google can vouch for current ownership of Gmail and hosted Workspace mailboxes.
            if email_domain != "gmail.com" and not user_data.hosted_domain:
                raise GoogleAccountSecurityERR()
            customer_make_is_google(user=user, oauth_id=user_data.oauth_id)
        else:
            raise OAuthProviderMismatchERR()
