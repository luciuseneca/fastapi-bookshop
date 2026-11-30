import pytest

from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.jwt.invalid import JwtInvalidERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.services.infrastructure.jwt.refresh_session import RefreshRotationResult


@pytest.mark.asyncio
async def test_customer_logout_from_device_revokes_rotated_session(
    customer_logout_usecase, jwt_refresh_session, start_refresh_session, current_refresh_jti,
):
    user_id = "1"
    refresh = await start_refresh_session(user_id)
    other = jwt_decode(await start_refresh_session(user_id))
    payload = jwt_decode(refresh)
    new_data = JWTRefreshTokenDTO(sub=user_id, session_id=payload.session_id)

    assert await jwt_refresh_session.rotate(
        user_id, payload.session_id, payload.jti, new_data.jti, jwt_refresh_session_time_conf(),
    ) == RefreshRotationResult.ROTATED

    with pytest.raises(JwtInvalidERR):
        await customer_logout_usecase.from_all_devices(refresh)

    await customer_logout_usecase.from_device(refresh)

    assert await current_refresh_jti(payload) is None
    assert await current_refresh_jti(other) == other.jti


@pytest.mark.asyncio
async def test_customer_logout_from_all_devices_success(
    customer_logout_usecase, start_refresh_session, current_refresh_jti,
):
    user_id = "1"
    first = await start_refresh_session(user_id)
    second = jwt_decode(await start_refresh_session(user_id))

    await customer_logout_usecase.from_all_devices(first)

    assert await current_refresh_jti(jwt_decode(first)) is None
    assert await current_refresh_jti(second) is None
