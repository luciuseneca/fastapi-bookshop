import asyncio

import pytest

from app.core.config.user.jwt.refresh_session_time import jwt_refresh_user_sessions_conf
from app.user.exception.jwt.invalid import JwtInvalidERR
from app.user.services.infrastructure.jwt.decode import jwt_decode_refresh


@pytest.mark.asyncio
async def test_refresh_sessions_limit_removes_oldest(
    jwt_refresh_update_usecase, jwt_refresh_session, start_refresh_session, customer_db, monkeypatch,
):
    user_id = str(customer_db.id)
    monkeypatch.setattr(jwt_refresh_session.settings.auth, "max_auth_user_sessions", 2)

    oldest = await start_refresh_session(user_id)
    other = await start_refresh_session(user_id)
    newest = await start_refresh_session(user_id)

    with pytest.raises(JwtInvalidERR):
        await jwt_refresh_update_usecase.execute(jwt_decode_refresh(oldest))

    await jwt_refresh_update_usecase.execute(jwt_decode_refresh(other))
    await jwt_refresh_update_usecase.execute(jwt_decode_refresh(newest))


@pytest.mark.asyncio
async def test_concurrent_logins_respect_session_limit(
    jwt_refresh_session, start_refresh_session, current_refresh_jti, redis_connection, monkeypatch,
):
    user_id = "1"
    limit = 2
    monkeypatch.setattr(jwt_refresh_session.settings.auth, "max_auth_user_sessions", limit)

    tokens = await asyncio.gather(*(start_refresh_session(user_id) for _ in range(6)))

    index = jwt_refresh_user_sessions_conf(user_id)
    assert await redis_connection.zcard(index) == limit
    current_jtis = [await current_refresh_jti(jwt_decode_refresh(token)) for token in tokens]
    assert sum(jti is not None for jti in current_jtis) == limit
