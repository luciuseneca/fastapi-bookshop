import pytest
import pytest_asyncio
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession
from app.core.config.base import get_settings
from app.core.config.user.jwt.refresh_session_time import (
    jwt_refresh_session_time_conf,
    jwt_refresh_user_sessions_conf,
)
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.shared.service.infrastructure.redis.clients import RedisClient

# user
@pytest_asyncio.fixture(scope="function")
async def otp_auth_session(redis_connection):
    settings = get_settings()
    redis_wrapper = RedisClient(redis_connection)

    return OtpAuthSession(
        redis=redis_wrapper,
        settings=settings,
    )


@pytest_asyncio.fixture(scope="function")
async def jwt_refresh_session(redis_connection):
    redis_wrapper = RedisClient(redis_connection)
    return JWTRefreshAuthSession(redis_connection=redis_wrapper)


@pytest.fixture
def jwt_generator():
    return JWTGenerator()

@pytest.fixture
def start_refresh_session(jwt_refresh_session, jwt_generator):
    async def start(user_id: str) -> str:
        data = JWTRefreshTokenDTO(sub=user_id)
        token = jwt_generator.refresh_token(data)
        await jwt_refresh_session.create(
            user_id, data.session_id, data.jti, jwt_refresh_session_time_conf(),
        )
        return token

    return start


@pytest.fixture
def current_refresh_jti(redis_connection):
    async def lookup(payload) -> str | None:
        index = jwt_refresh_user_sessions_conf(payload.sub)
        return await redis_connection.get(f"{index}:session:{payload.session_id}")

    return lookup
