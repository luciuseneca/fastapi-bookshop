import pytest
from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.exception.otp.expire import OtpExpiredERR
from app.user.exception.otp.invalid import OtpInvalidERR
from app.user.services.infrastructure.otp.auth_session import otp_generate_session_id
from app.core.config.user.otp.test.dto import otp_test_conf
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.exception.customer.exists import CustomerNotFoundERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.core.config.base import get_settings

settings = get_settings()

@pytest.mark.asyncio
async def test_customer_login_confirm_success(
    customer_authorization_usecase,
    customer_db,
    otp_auth_session,
    current_refresh_jti,
    clean_redis,
):
    otp = OtpDTO(
        owner=customer_db.email,
        purpose=OtpPurpose.LOGIN,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    user_data = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp=otp.code,
    )

    tokens = await customer_authorization_usecase.login_confirm(user_data)

    assert tokens.access_token
    assert tokens.refresh_token

    otp = await otp_auth_session.get(otp.session_id)
    assert otp is None

    payload = jwt_decode(tokens.refresh_token)
    assert payload.session_id
    assert await current_refresh_jti(payload) == payload.jti


@pytest.mark.asyncio
async def test_customer_login_confirm_invalid_code(
    customer_authorization_usecase,
    customer_db,
    otp_auth_session,
    clean_redis,
):
    otp = OtpDTO(
        owner=customer_db.email,
        purpose=OtpPurpose.LOGIN,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    reqt = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp="000000",
    )

    with pytest.raises(OtpInvalidERR):
        await customer_authorization_usecase.login_confirm(reqt)


@pytest.mark.asyncio
async def test_customer_login_confirm_expired_session(
    customer_authorization_usecase,
):
    reqt = CustomerAuthConfirmREQT(
        session_id=otp_generate_session_id(),
        otp=otp_test_conf.code,
    )

    with pytest.raises(OtpExpiredERR):
        await customer_authorization_usecase.login_confirm(reqt)


@pytest.mark.asyncio
async def test_customer_login_confirm_customer_not_found(
    customer_authorization_usecase,
    otp_auth_session,
    clean_redis,
):
    otp = OtpDTO(
        owner="unavailable@email.com",
        purpose=OtpPurpose.LOGIN,
        code=otp_test_conf.code,
        session_id=otp_generate_session_id(),
        ttl=otp_test_conf.ttl,
    )
    await otp_auth_session.create(otp)

    reqt = CustomerAuthConfirmREQT(
        session_id=otp.session_id,
        otp=otp.code,
    )

    with pytest.raises(CustomerNotFoundERR):
        await customer_authorization_usecase.login_confirm(reqt)