from unittest.mock import AsyncMock

import pytest
from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.exception.otp.expire import OtpExpiredERR
from app.user.exception.otp.invalid import OtpInvalidERR
from app.user.services.infrastructure.otp.auth_session import otp_generate_session_id
from app.user.db.postgres.models import UserStatusENUM
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.exception.customer.exists import CustomerNotFoundERR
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
    jwt_refresh_session,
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

    refresh_exists = await jwt_refresh_session.is_exists(payload.jti)
    assert refresh_exists is True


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
