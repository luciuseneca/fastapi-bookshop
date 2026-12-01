from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.core.config.user.jwt.roles import client_role_to_jwt_role
from app.user.db.postgres.models import UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.user.dto.jwt.access import JWTAccessTokenDTO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.jwt.invalid import JwtInvalidERR
from app.user.exception.jwt.replay_detected import JwtRefreshReplayDetectedERR
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession, RefreshRotationResult


class JwtRefreshTokenUpdateUC:
    def __init__(
        self,
        jwt_refresh_session: JWTRefreshAuthSession,
        jwt_generator: JWTGenerator,
        user_repository: CustomerSQLAlchemyREPO,
    ):
        self.jwt_generator = jwt_generator
        self.jwt_refresh_session = jwt_refresh_session
        self.user_repository = user_repository

    async def execute(self, payload: CustomerAuthorizedDTO) -> tuple[str, str]:
        """Rotate a refresh session using claims verified at the API boundary."""
        user_id = str(payload.sub)

        # Берём актуальные статус и роль из БД перед выпуском токенов.
        user = await self.user_repository.get_by_id(int(user_id))
        if user is None or user.status != UserStatusENUM.ACTIVE:
            await self.jwt_refresh_session.remove(user_id, payload.session_id, payload.jti)
            raise JwtInvalidERR()

        # Старые JWT получают ID цепочки из первого JTI при первой ротации.
        refresh_data = JWTRefreshTokenDTO(sub=user_id, session_id=payload.session_id or payload.jti)
        new_refresh = self.jwt_generator.refresh_token(refresh_data)
        new_access = self.jwt_generator.access_token(
            JWTAccessTokenDTO(sub=user_id, role=client_role_to_jwt_role(user.role))
        )

        result = await self.jwt_refresh_session.rotate(
            user_id=user_id,
            session_id=payload.session_id,
            jti=payload.jti,
            new_jti=refresh_data.jti,
            ttl=jwt_refresh_session_time_conf(),
        )
        if result == RefreshRotationResult.REPLAY:
            raise JwtRefreshReplayDetectedERR()
        if result == RefreshRotationResult.INVALID:
            raise JwtInvalidERR()

        return new_access, new_refresh
