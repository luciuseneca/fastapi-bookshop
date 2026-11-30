from app.user.exception.jwt.invalid import JwtInvalidERR, JwtInvalidFormatERR
from app.user.services.infrastructure.jwt.decode import jwt_decode_refresh
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession


class CustomerLogoutUC:
    def __init__(self, jwt_refresh_session: JWTRefreshAuthSession):
        self.jwt_refresh_session = jwt_refresh_session

    async def from_device(self, refresh_token: str) -> None:
        try:
            payload = jwt_decode_refresh(refresh_token)
        except (JwtInvalidERR, JwtInvalidFormatERR):
            return

        await self.jwt_refresh_session.remove(str(payload.sub), payload.session_id, payload.jti)

    async def from_all_devices(self, refresh_token: str) -> None:
        payload = jwt_decode_refresh(refresh_token)
        removed = await self.jwt_refresh_session.remove_all_user_sessions(
            str(payload.sub), payload.session_id, payload.jti,
        )
        if not removed:
            raise JwtInvalidERR()
