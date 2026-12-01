import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from app.user.api.requests.customer.register import CustomerRegisterREQT
from app.user.exception.customer.exists import CustomerAlreadyExistsERR
from app.user.exception.otp.expire import OtpNotExpiredERR
from app.user.exception.otp.issuance import OtpDeliveryUnavailableERR, OtpIdempotencyConflictERR
from app.user.db.postgres.models import UserStatusENUM
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.services.infrastructure.otp.auth_session import otp_generate_session_id
from app.core.config.base import get_settings
from app.user.services.infrastructure.customer.check_password import user_check_password
from app.core.config.user.otp.test.dto import otp_test_conf
from app.core.config.user.test.dto import user_test_conf

settings = get_settings()

@pytest.mark.asyncio
@patch("app.user.services.usecase.customer.authentication.send_otp_email.kiq")
async def test_customer_register_success(
    mock_send_email,
    customer_authentication_usecase,
    customer_register_reqt,
    customer_repository,
    otp_auth_session,
    clean_redis,
):
    attempt = await customer_authentication_usecase.register(
        customer_register_reqt
    )

    user = await customer_repository.get_by_email(
        customer_register_reqt.email
    )
    assert user is not None
    assert user.email == customer_register_reqt.email
    assert user.username == customer_register_reqt.username
    assert user.status == UserStatusENUM.PENDING_VERIFICATION
    assert user_check_password(customer_register_reqt.password, user.password)

    mock_send_email.assert_awaited_once_with(str(attempt.session_id))

    otp = await otp_auth_session.get_by_owner(
        owner=customer_register_reqt.email, purpose=OtpPurpose.REGISTER,
    )
    assert otp is not None
    assert otp.owner == customer_register_reqt.email
    assert otp.code.isdigit()
    assert len(otp.code) == settings.otp.length
    assert otp.session_id == attempt.session_id


@pytest.mark.asyncio
@patch("app.user.services.usecase.customer.authentication.send_otp_email.kiq")
async def test_registration_key_is_bound_to_original_credentials(
    queue, customer_authentication_usecase, customer_repository, customer_register_reqt,
):
    key = uuid4()
    request = customer_register_reqt
    first = await customer_authentication_usecase.register(request, key)
    assert (await customer_authentication_usecase.register(request, key)).session_id == first.session_id

    for changed in (
        {"username": "Changed reader"},
        {"password": "OtherPassword4!"},
        {"email": "other-reader@example.org"},
    ):
        with pytest.raises(OtpIdempotencyConflictERR):
            await customer_authentication_usecase.register(request.model_copy(update=changed), key)

    queue.assert_awaited_once_with(str(first.session_id))
    user = await customer_repository.get_by_email(request.email)
    assert user.username == request.username
    assert user_check_password(request.password, user.password)
    assert await customer_repository.get_by_email("other-reader@example.org") is None


@pytest.mark.asyncio
@patch("app.user.services.usecase.customer.authentication.send_otp_email.kiq")
async def test_registration_resumes_after_commit_before_ready(
    queue, customer_authentication_usecase, customer_repository, customer_register_reqt,
    otp_auth_session, monkeypatch,
):
    key = uuid4()
    request = customer_register_reqt
    with monkeypatch.context() as context:
        mark = AsyncMock(side_effect=RedisConnectionError())
        context.setattr(otp_auth_session, "mark_registration_ready", mark)
        with pytest.raises(OtpDeliveryUnavailableERR):
            await customer_authentication_usecase.register(request, key)

    session_id = mark.await_args.args[1]
    queue.assert_not_awaited()
    assert await otp_auth_session.get(session_id) is None
    user = await customer_repository.get_by_email(request.email)
    assert user.status == UserStatusENUM.PENDING_VERIFICATION

    attempt = await customer_authentication_usecase.register(request, key)
    assert attempt.session_id == session_id
    assert await otp_auth_session.get(session_id) is not None
    queue.assert_awaited_once_with(str(session_id))


@pytest.mark.asyncio
async def test_customer_register_customer_already_exists(
    customer_authentication_usecase,
    customer_register_reqt,
    customer_db,
):
    with pytest.raises(CustomerAlreadyExistsERR):
        await customer_authentication_usecase.register(
            customer_register_reqt
        )


@pytest.mark.asyncio
async def test_customer_register_otp_not_expired(
    customer_authentication_usecase,
    customer_register_reqt,
    otp_auth_session,
    clean_redis,
):
    await otp_auth_session.create(
        OtpDTO(
            owner=customer_register_reqt.email,
            purpose=OtpPurpose.REGISTER,
            code=otp_test_conf.code,
            session_id=otp_generate_session_id(),
            ttl=otp_test_conf.ttl,
        )
    )

    with pytest.raises(OtpNotExpiredERR):
        await customer_authentication_usecase.register(
            customer_register_reqt
        )


@pytest.mark.asyncio
@patch("app.user.services.usecase.customer.authentication.send_otp_email.kiq")
async def test_customer_register_update_credentials(
    mock_send_email,
    customer_authentication_usecase,
    customer_repository,
    pending_customer_db,
    clean_redis,
):
    user_data = CustomerRegisterREQT(
        email=user_test_conf.email,
        username=user_test_conf.username,
        password="Newpassword1243$",
    )

    otp_session_id = await customer_authentication_usecase.register(
        user_data
    )
    assert otp_session_id is not None

    user = await customer_repository.get_by_email(user_data.email)
    assert user is not None

    assert user_check_password(user_data.password, user.password)
    assert user.username == user_data.username
    assert user.status == UserStatusENUM.PENDING_VERIFICATION
    assert user.id == pending_customer_db.id

@pytest.mark.asyncio
async def test_registration_releases_otp_after_database_error(
    customer_authentication_usecase, customer_register_reqt, customer_repository,
    otp_auth_session, monkeypatch,
):
    queue = AsyncMock()
    monkeypatch.setattr(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq", queue,
    )
    fail_save = AsyncMock(side_effect=RuntimeError("database unavailable"))
    with monkeypatch.context() as context:
        context.setattr(customer_repository, "save", fail_save)
        with pytest.raises(RuntimeError, match="database unavailable"):
            await customer_authentication_usecase.register(customer_register_reqt)

    queue.assert_not_awaited()
    assert await otp_auth_session.get_by_owner(customer_register_reqt.email, OtpPurpose.REGISTER) is None
    assert await customer_authentication_usecase.register(customer_register_reqt)
    queue.assert_awaited_once()


@pytest.mark.asyncio
async def test_disabled_customer_cannot_register_again(
    customer_authentication_usecase,
    customer_repository,
    customer_db,
    db_session,
    otp_auth_session,
    monkeypatch,
):
    customer_db.status = UserStatusENUM.DISABLED
    await db_session.flush()
    original_username, original_password = customer_db.username, customer_db.password
    queue = AsyncMock()
    monkeypatch.setattr(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq", queue,
    )
    request = CustomerRegisterREQT(
        email=customer_db.email,
        username="Updated reader",
        password="Newpassword1243$",
    )

    with pytest.raises(CustomerAlreadyExistsERR):
        await customer_authentication_usecase.register(request)

    await db_session.refresh(customer_db)
    assert customer_db.status == UserStatusENUM.DISABLED
    assert (customer_db.username, customer_db.password) == (original_username, original_password)
    assert await customer_repository.get_by_email_and_active(request.email) is None
    assert await otp_auth_session.get_by_owner(request.email, OtpPurpose.REGISTER) is None
    queue.assert_not_awaited()
