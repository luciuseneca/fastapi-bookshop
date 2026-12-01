import pytest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.user.dto.otp.base import OtpAttempt, OtpPurpose
from app.user.exception.otp.expire import OtpNotExpiredERR
from app.user.exception.otp.issuance import OtpDeliveryUnavailableERR
from app.user.exception.customer.invalid_creds import CustomerInvalidCredentialsERR

@pytest.mark.asyncio
async def test_login_success(
    customer_authentication_usecase,
    fake_customer_repository,
    fake_otp_repository,
    fake_customer,
    customer_login_reqt,
):
    fake_customer_repository.get_by_email_and_active.return_value = fake_customer
    session_id = uuid4()
    fake_otp_repository.create.return_value = OtpAttempt(session_id, 120)
    fake_otp_repository.claim_publication.return_value = ("claimed", 120)
    fake_otp_repository.finish_publication.return_value = 120

    with patch(
        "app.user.services.usecase.customer.authentication.user_check_password_async",
        return_value=True,
    ), patch(
        "app.user.services.usecase.customer.authentication.generate_otp",
        return_value="123456",
    ), patch(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq",
        new_callable=AsyncMock,
    ) as mock_send_email:
        attempt = await customer_authentication_usecase.login(customer_login_reqt)

        assert attempt.session_id == session_id
        fake_otp_repository.create.assert_awaited_once()
        assert fake_otp_repository.create.await_args.args[0].purpose == OtpPurpose.LOGIN
        mock_send_email.assert_awaited_once_with(str(session_id))


@pytest.mark.asyncio
async def test_login_customer_not_found(
    customer_authentication_usecase,
    fake_customer_repository,
    customer_login_reqt,
):
    fake_customer_repository.get_by_email_and_active.return_value = None

    with pytest.raises(CustomerInvalidCredentialsERR):
        await customer_authentication_usecase.login(customer_login_reqt)


@pytest.mark.asyncio
async def test_login_otp_not_expired(
    customer_authentication_usecase,
    fake_customer_repository,
    fake_otp_repository,
    fake_customer,
    customer_login_reqt,
):
    fake_customer_repository.get_by_email_and_active.return_value = fake_customer
    fake_otp_repository.create.side_effect = OtpNotExpiredERR()

    with patch(
        "app.user.services.usecase.customer.authentication.user_check_password_async",
        return_value=True,
    ):
        with pytest.raises(OtpNotExpiredERR):
            await customer_authentication_usecase.login(customer_login_reqt)

@pytest.mark.asyncio
async def test_login_releases_only_publication_lease_if_enqueue_fails(
    customer_authentication_usecase,
    fake_customer_repository,
    fake_otp_repository,
    fake_customer,
    customer_login_reqt,
):
    fake_customer_repository.get_by_email_and_active.return_value = fake_customer
    session_id = uuid4()
    fake_otp_repository.create.return_value = OtpAttempt(session_id, 120)
    fake_otp_repository.claim_publication.return_value = ("claimed", 120)
    with patch(
        "app.user.services.usecase.customer.authentication.user_check_password_async",
        return_value=True,
    ), patch(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq",
        new_callable=AsyncMock,
        side_effect=RuntimeError("queue unavailable"),
    ):
        with pytest.raises(OtpDeliveryUnavailableERR):
            await customer_authentication_usecase.login(customer_login_reqt)

    fake_otp_repository.cancel.assert_not_awaited()
    token = fake_otp_repository.claim_publication.await_args.args[1]
    fake_otp_repository.finish_publication.assert_awaited_once_with(session_id, token, queued=False)
