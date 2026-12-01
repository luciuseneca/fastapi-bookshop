import pytest
from unittest.mock import patch
from app.user.exception.otp.expire import OtpNotExpiredERR
from app.user.exception.customer.invalid_creds import CustomerInvalidCredentialsERR
from app.user.services.infrastructure.otp.auth_session import otp_generate_session_id
from app.core.config.user.test.dto import user_test_conf
from app.core.config.user.otp.test.dto import otp_test_conf
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.core.config.base import get_settings

settings = get_settings()

@pytest.mark.asyncio
@patch("app.user.services.usecase.customer.authentication.send_otp_email.kiq")
async def test_customer_login_success(
    mock_send_email,
    customer_authentication_usecase,
    customer_login_reqt,
    customer_db,
    clean_redis, 
    otp_auth_session,
):
    attempt = await customer_authentication_usecase.login(
        customer_login_reqt
    )
    mock_send_email.assert_awaited_once_with(str(attempt.session_id))

    otp = await otp_auth_session.get_by_owner(
        owner=customer_login_reqt.email, purpose=OtpPurpose.LOGIN,
    )
    assert otp is not None
    assert otp.owner == customer_login_reqt.email
    assert otp.code.isdigit()
    assert len(otp.code) == settings.otp.length
    assert otp.session_id == attempt.session_id


@pytest.mark.asyncio
async def test_customer_login_invalid_creds(
    customer_authentication_usecase,
):
    request = {
        "email": "notfound@example.com",
        "password": user_test_conf.password,
    }

    with pytest.raises(CustomerInvalidCredentialsERR):
        await customer_authentication_usecase.login(
            type("Req", (), request)()
        )


@pytest.mark.asyncio
async def test_customer_login_otp_not_expired(
    customer_authentication_usecase,
    otp_auth_session,
    customer_login_reqt,
    customer_db,
    clean_redis,
):
    await otp_auth_session.create(
        OtpDTO(
            owner=customer_login_reqt.email,
            purpose=OtpPurpose.LOGIN,
            code=otp_test_conf.code,
            session_id=otp_generate_session_id(),
            ttl=otp_test_conf.ttl,
        )
    )

    with pytest.raises(OtpNotExpiredERR):
        await customer_authentication_usecase.login(
            customer_login_reqt
        )
