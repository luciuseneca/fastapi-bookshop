from enum import IntEnum

from redis.exceptions import RedisError

from app.core.config.base import get_settings
from app.core.config.user.jwt.refresh_session_time import jwt_refresh_user_sessions_conf
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.services.infrastructure.jwt.refresh_scripts import (
    CREATE_REFRESH_SESSION,
    REVOKE_ALL_REFRESH_SESSIONS,
    REVOKE_REFRESH_SESSION,
    ROTATE_REFRESH_SESSION,
)


class RefreshRotationResult(IntEnum):
    INVALID = 0
    ROTATED = 1
    REPLAY = 2


class RefreshSessionCreationError(RuntimeError):
    pass


class JWTRefreshAuthSession:
    def __init__(self, redis_connection: RedisClient):
        self._redis = redis_connection
        self.settings = get_settings()

    async def create(self, user_id: str, session_id: str, jti: str, ttl: int) -> None:
        try:
            created = await self._redis.eval(
                CREATE_REFRESH_SESSION,
                keys=[jwt_refresh_user_sessions_conf(user_id)],
                args=[session_id, jti, ttl, self.settings.auth.max_auth_user_sessions],
            )
        except RedisError as exc:
            raise RefreshSessionCreationError("Could not create a refresh session") from exc
        if not created:
            raise RefreshSessionCreationError("Could not create a refresh session")

    async def rotate(
        self,
        user_id: str,
        session_id: str | None,
        jti: str,
        new_jti: str,
        ttl: int,
    ) -> RefreshRotationResult:
        result = await self._redis.eval(
            ROTATE_REFRESH_SESSION,
            keys=[jwt_refresh_user_sessions_conf(user_id)],
            args=[*self._token_args(user_id, session_id, jti), new_jti, ttl],
        )
        return RefreshRotationResult(result)

    async def remove(self, user_id: str, session_id: str | None, jti: str) -> None:
        await self._redis.eval(
            REVOKE_REFRESH_SESSION,
            keys=[jwt_refresh_user_sessions_conf(user_id)],
            args=self._token_args(user_id, session_id, jti),
        )

    async def remove_all_user_sessions(
        self, user_id: str, session_id: str | None, jti: str,
    ) -> bool:
        return bool(await self._redis.eval(
            REVOKE_ALL_REFRESH_SESSIONS,
            keys=[jwt_refresh_user_sessions_conf(user_id)],
            args=self._token_args(user_id, session_id, jti),
        ))

    @staticmethod
    def _token_args(user_id: str, session_id: str | None, jti: str) -> list[str | int]:
        return [user_id, session_id if session_id is not None else jti, jti, int(session_id is None)]
