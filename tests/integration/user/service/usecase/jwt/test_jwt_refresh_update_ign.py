import asyncio
import time

import pytest

from app.core.config.base import get_settings
from app.core.config.user.jwt.refresh_session_time import (
    jwt_refresh_session_time_conf,
    jwt_refresh_user_sessions_conf,
)
from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER, AUTHORIZED_MANAGER
from app.core.config.user.test.dto import user_test_conf
from app.support.api.requests.manager_login import ManagerLoginREQT
from app.support.db.sqlalchemy.repositories.manager import ManagerSQLAlchemyRepository
from app.support.usecase.manager.login import ManagerLoginUC
from app.user.db.postgres.models import UserRoleENUM
from app.user.dto.jwt.access import JWTAccessTokenDTO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.exception.jwt.invalid import JwtInvalidERR
from app.user.exception.jwt.replay_detected import JwtRefreshReplayDetectedERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.services.infrastructure.jwt.encode import jwt_encode
from app.user.services.infrastructure.jwt.refresh_session import RefreshRotationResult


@pytest.mark.asyncio
async def test_jwt_refresh_update_success(
    jwt_refresh_update_usecase, start_refresh_session, current_refresh_jti, customer_db,
):
    refresh = await start_refresh_session(str(customer_db.id))
    original = jwt_decode(refresh)

    new_access, new_refresh = await jwt_refresh_update_usecase.execute(refresh)
    new_payload = jwt_decode(new_refresh)

    assert jwt_decode(new_access).role == AUTHORIZED_CUSTOMER
    assert original.session_id
    assert new_payload.session_id == original.session_id
    assert new_payload.jti != original.jti
    assert await current_refresh_jti(original) == new_payload.jti


@pytest.mark.asyncio
async def test_jwt_refresh_update_rejects_missing_session(
    jwt_refresh_update_usecase, jwt_generator, start_refresh_session, customer_db,
):
    user_id = str(customer_db.id)
    active = await start_refresh_session(user_id)
    missing = jwt_generator.refresh_token(JWTRefreshTokenDTO(sub=user_id))

    with pytest.raises(JwtInvalidERR):
        await jwt_refresh_update_usecase.execute(missing)

    await jwt_refresh_update_usecase.execute(active)


@pytest.mark.asyncio
async def test_access_token_is_rejected_by_refresh(
    jwt_refresh_update_usecase, jwt_generator, start_refresh_session, customer_db,
):
    user_id = str(customer_db.id)
    active = await start_refresh_session(user_id)
    access = jwt_generator.access_token(JWTAccessTokenDTO(sub=user_id, role=AUTHORIZED_CUSTOMER))

    with pytest.raises(JwtInvalidERR):
        await jwt_refresh_update_usecase.execute(access)

    await jwt_refresh_update_usecase.execute(active)


@pytest.mark.asyncio
async def test_concurrent_refresh_revokes_only_reused_session(
    jwt_refresh_update_usecase, start_refresh_session, current_refresh_jti, customer_db, monkeypatch,
):
    user_id = str(customer_db.id)
    refresh = await start_refresh_session(user_id)
    other_refresh = await start_refresh_session(user_id)
    barrier = asyncio.Barrier(2)

    async def get_active_user(_):
        await barrier.wait()
        return customer_db

    with monkeypatch.context() as patch:
        patch.setattr(jwt_refresh_update_usecase.user_repository, "get_by_id", get_active_user)
        results = await asyncio.wait_for(
            asyncio.gather(
                jwt_refresh_update_usecase.execute(refresh),
                jwt_refresh_update_usecase.execute(refresh),
                return_exceptions=True,
            ),
            timeout=5,
        )

    assert sum(isinstance(result, tuple) for result in results) == 1
    assert sum(isinstance(result, JwtRefreshReplayDetectedERR) for result in results) == 1
    assert await current_refresh_jti(jwt_decode(refresh)) is None
    await jwt_refresh_update_usecase.execute(other_refresh)


@pytest.mark.asyncio
async def test_legacy_refresh_migrates_and_replay_revokes_its_descendants(
    jwt_refresh_update_usecase, start_refresh_session, customer_db, redis_connection,
):
    user_id = str(customer_db.id)
    legacy_jti = JWTRefreshTokenDTO(sub=user_id).jti
    legacy = jwt_encode({
        get_settings().jwt.type_field: get_settings().jwt.refresh_token_field,
        "sub": user_id,
        "jti": legacy_jti,
    })
    legacy_key = f"refresh:{legacy_jti}"
    index = jwt_refresh_user_sessions_conf(user_id)
    await redis_connection.set(legacy_key, user_id, ex=jwt_refresh_session_time_conf())
    await redis_connection.zadd(index, {legacy_jti: time.time()})

    other_refresh = await start_refresh_session(user_id)
    _, migrated = await jwt_refresh_update_usecase.execute(legacy)
    _, descendant = await jwt_refresh_update_usecase.execute(migrated)
    assert jwt_decode(descendant).session_id == legacy_jti
    assert not await redis_connection.exists(legacy_key)
    assert await redis_connection.zscore(index, legacy_jti) is None

    with pytest.raises(JwtRefreshReplayDetectedERR):
        await jwt_refresh_update_usecase.execute(legacy)

    with pytest.raises(JwtInvalidERR):
        await jwt_refresh_update_usecase.execute(descendant)

    await jwt_refresh_update_usecase.execute(other_refresh)


@pytest.mark.asyncio
async def test_retrying_same_redis_rotation_keeps_successor(
    jwt_refresh_session, start_refresh_session, current_refresh_jti,
):
    user_id = "1"
    original = jwt_decode(await start_refresh_session(user_id))
    successor = JWTRefreshTokenDTO(sub=user_id, session_id=original.session_id)
    for _ in range(2):
        result = await jwt_refresh_session.rotate(
            user_id, original.session_id, original.jti, successor.jti,
            jwt_refresh_session_time_conf(),
        )
        assert result == RefreshRotationResult.ROTATED

    assert await current_refresh_jti(original) == successor.jti


@pytest.mark.asyncio
async def test_manager_login_creates_refresh_session_and_rotation_preserves_role(
    jwt_refresh_update_usecase, jwt_refresh_session, jwt_generator, customer_db, db_session,
):
    customer_db.role = UserRoleENUM.MANAGER
    await db_session.flush()
    manager_login = ManagerLoginUC(
        ManagerSQLAlchemyRepository(db_session), jwt_refresh_session, jwt_generator,
    )
    tokens = await manager_login.execute(
        ManagerLoginREQT(email=customer_db.email, password=user_test_conf.password),
    )
    original = jwt_decode(tokens.refresh_token)

    access, refresh = await jwt_refresh_update_usecase.execute(tokens.refresh_token)

    assert original.session_id
    assert jwt_decode(refresh).session_id == original.session_id
    assert jwt_decode(access).role == AUTHORIZED_MANAGER
