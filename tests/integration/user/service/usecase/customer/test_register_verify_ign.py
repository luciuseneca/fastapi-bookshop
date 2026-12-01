from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.exception.otp.expire import OtpExpiredERR
from app.user.exception.otp.invalid import OtpInvalidERR
from app.user.services.infrastructure.otp.auth_session import otp_generate_session_id
from app.user.db.postgres.models import UserStatusENUM
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.exception.customer.exists import CustomerNotFoundERR
from app.user.exception.customer.registration import RegistrationConfirmedSignInERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.core.config.base import get_settings
from app.core.config.user.otp.test.dto import otp_test_conf

settings = get_settings()

@pytest.mark.asyncio
async def test_customer_register_confirm_success(
    customer_authorization_usecase,
    customer_repository,
    pending_customer_db,
    otp_auth_session,
    current_refresh_jti,
    clean_redis,
):
    otp = OtpDTO(
        owner=pending_customer_db.email,
        purpose=OtpPurpose.REGISTER,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    user_data = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp=otp.code,
    )

    tokens = await customer_authorization_usecase.register_confirm(user_data)

    assert tokens.access_token
    assert tokens.refresh_token

    updated_user = await customer_repository.get_by_email(pending_customer_db.email)

    assert updated_user.status == UserStatusENUM.ACTIVE

    otp = await otp_auth_session.get(otp.session_id)
    assert otp is None

    payload = jwt_decode(tokens.refresh_token)

    assert payload.session_id
    assert await current_refresh_jti(payload) == payload.jti


@pytest.mark.asyncio
async def test_customer_can_sign_in_after_refresh_session_creation_fails(
    customer_authorization_usecase,
    customer_repository,
    pending_customer_db,
    otp_auth_session,
    jwt_refresh_session,
    current_refresh_jti,
    monkeypatch,
):
    registration = OtpDTO(
        owner=pending_customer_db.email,
        purpose=OtpPurpose.REGISTER,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(registration)
    request = CustomerAuthConfirmREQT(session_id=registration.session_id, otp=registration.code)

    with monkeypatch.context() as patch:
        create = AsyncMock(side_effect=RedisTimeoutError())
        patch.setattr(jwt_refresh_session._redis, "eval", create)
        with pytest.raises(RegistrationConfirmedSignInERR):
            await customer_authorization_usecase.register_confirm(request)

        active_customer = await customer_repository.get_by_email_and_active(registration.owner)
        assert active_customer is not None
        assert active_customer.interests_onboarding_pending
        assert await otp_auth_session.get(registration.session_id) is None
        with pytest.raises(OtpExpiredERR):
            await customer_authorization_usecase.register_confirm(request)
        create.assert_awaited_once()

    login = replace(registration, purpose=OtpPurpose.LOGIN, session_id=otp_generate_session_id())
    await otp_auth_session.create(login)
    tokens = await customer_authorization_usecase.login_confirm(
        CustomerAuthConfirmREQT(session_id=login.session_id, otp=login.code),
    )
    payload = jwt_decode(tokens.refresh_token)
    assert payload.sub == str(active_customer.id)
    assert await current_refresh_jti(payload) == payload.jti


@pytest.mark.asyncio
async def test_customer_register_confirm_invalid_code(
    customer_authorization_usecase,
    pending_customer_db,
    otp_auth_session,
    clean_redis,
):
    otp = OtpDTO(
        owner=pending_customer_db.email,
        purpose=OtpPurpose.REGISTER,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    user_data = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp="000000",
    )

    with pytest.raises(OtpInvalidERR):
        await customer_authorization_usecase.register_confirm(user_data)


@pytest.mark.asyncio
async def test_customer_register_confirm_expired_session(
    customer_authorization_usecase,
):
    user_data = CustomerAuthConfirmREQT(
        session_id=otp_generate_session_id(),
        otp=otp_test_conf.code,
    )

    with pytest.raises(OtpExpiredERR):
        await customer_authorization_usecase.register_confirm(user_data)


@pytest.mark.asyncio
async def test_customer_register_confirm_customer_not_found(
    customer_authorization_usecase,
    otp_auth_session,
    clean_redis,
):
    otp = OtpDTO(
        owner="unavailable@email.com",
        purpose=OtpPurpose.REGISTER,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    user_data = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp=otp.code,
    )

    with pytest.raises(CustomerNotFoundERR):
        await customer_authorization_usecase.register_confirm(user_data)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [UserStatusENUM.ACTIVE, UserStatusENUM.DISABLED])
async def test_customer_register_confirm_requires_pending_status(
    status,
    customer_authorization_usecase,
    customer_db,
    db_session,
    otp_auth_session,
    jwt_refresh_session,
    monkeypatch,
):
    customer_db.status = status
    await db_session.flush()
    create_refresh_session = AsyncMock()
    monkeypatch.setattr(jwt_refresh_session, "create", create_refresh_session)
    otp = OtpDTO(
        owner=customer_db.email,
        purpose=OtpPurpose.REGISTER,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    user_data = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp=otp.code,
    )

    with pytest.raises(CustomerNotFoundERR):
        await customer_authorization_usecase.register_confirm(user_data)

    await db_session.refresh(customer_db)
    assert customer_db.status == status
    assert not customer_db.interests_onboarding_pending
    create_refresh_session.assert_not_awaited()
