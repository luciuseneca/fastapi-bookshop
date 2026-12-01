from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.db.postgres.models import UserModel, UserRoleENUM, UserStatusENUM
from app.user.exception.customer.exists import CustomerAlreadyExistsERR
from app.user.services.infrastructure.jwt.decode import jwt_decode_refresh


@pytest.mark.asyncio
async def test_customer_email_lookup_and_uniqueness_share_case_rules(customer_repository, db_session):
    user = await customer_repository.save(UserModel(
        email="Reader@EXAMPLE.ORG",
        username="case-sensitive-seed",
        role=UserRoleENUM.CUSTOMER,
        status=UserStatusENUM.ACTIVE,
    ))

    assert (await customer_repository.get_by_email("reader@example.org")).id == user.id
    assert (await customer_repository.get_by_email_and_active("READER@example.org")).id == user.id

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(UserModel(
                email="reader@example.org",
                username="another-reader",
                role=UserRoleENUM.MANAGER,
                status=UserStatusENUM.ACTIVE,
            ))
            await db_session.flush()


@pytest.mark.asyncio
async def test_registration_reports_email_collision_with_other_role(
    customer_repository, customer_authentication_usecase, customer_register_reqt, monkeypatch,
):
    await customer_repository.save(UserModel(
        email=customer_register_reqt.email.upper(),
        username="manager-with-existing-email",
        role=UserRoleENUM.MANAGER,
        status=UserStatusENUM.ACTIVE,
    ))
    queue = AsyncMock()
    monkeypatch.setattr(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq", queue,
    )

    with pytest.raises(CustomerAlreadyExistsERR):
        await customer_authentication_usecase.register(customer_register_reqt)

    queue.assert_not_awaited()


@pytest.mark.asyncio
async def test_login_keeps_legacy_unicode_otp_bound_to_resolved_account(
    customer_db, db_session, customer_login_reqt, customer_authentication_usecase,
    customer_authorization_usecase, otp_auth_session, monkeypatch,
):
    customer_db.email = "\u0130stanbul@example.org"
    await db_session.flush()
    request = customer_login_reqt.model_copy(update={"email": customer_db.email})
    monkeypatch.setattr(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq", AsyncMock(),
    )

    attempt = await customer_authentication_usecase.login(request)
    otp = await otp_auth_session.get(attempt.session_id)
    assert otp.owner == customer_db.email

    response = await customer_authorization_usecase.login_confirm(
        CustomerAuthConfirmREQT(session_id=attempt.session_id, otp=otp.code),
    )
    assert str(jwt_decode_refresh(response.refresh_token).sub) == str(customer_db.id)
