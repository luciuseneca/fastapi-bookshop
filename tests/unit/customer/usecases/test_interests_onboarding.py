from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import pytest

from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.db.postgres.models import OAuthProviderENUM, UserModel, UserRoleENUM, UserStatusENUM
from app.user.dto.otp.base import OtpPurpose
from app.user.exception.customer.not_active import CustomerNotActiveERR
from app.user.services.usecase.customer.authorization import CustomerAuthorizationUC
from app.user.services.usecase.ouath import google_authorization


@pytest.mark.asyncio
async def test_signup_schedules_interests_once_and_returning_email_login_preserves_skip(monkeypatch):
    user = UserModel(
        id=1, email="reader@example.org", username="reader",
        status=UserStatusENUM.PENDING_VERIFICATION,
        interests_onboarding_pending=False,
    )
    repository = AsyncMock()
    repository.get_by_email.return_value = user
    repository.get_by_email_and_active.return_value = user
    otp_auth_session = AsyncMock()
    otp_auth_session.get_owner.return_value = user.email
    use_case = CustomerAuthorizationUC(
        AsyncMock(), repository, otp_auth_session, AsyncMock(), Mock(), Mock(),
    )
    monkeypatch.setattr(use_case, "_jwt_tokens", AsyncMock())
    register_request = CustomerAuthConfirmREQT(session_id=uuid4(), otp="123456")
    login_request = CustomerAuthConfirmREQT(session_id=uuid4(), otp="654321")

    await use_case.register_confirm(register_request)
    repository.save.assert_awaited_once_with(user)
    assert user.status == UserStatusENUM.ACTIVE
    assert user.interests_onboarding_pending

    user.interests_onboarding_pending = False
    await use_case.login_confirm(login_request)
    assert not user.interests_onboarding_pending
    otp_auth_session.verify_and_consume.assert_has_awaits([
        call(register_request.session_id, user.email, OtpPurpose.REGISTER, register_request.otp),
        call(login_request.session_id, user.email, OtpPurpose.LOGIN, login_request.otp),
    ])


@pytest.mark.asyncio
async def test_google_schedules_interests_for_new_account_only():
    google_user = CustomerOauthREQT(
        email="google-reader@example.org", oauth_id="google-account",
    )
    repository = AsyncMock()
    repository.get_by_oauth_identity.return_value = None
    repository.get_by_email.return_value = None
    repository.create_oauth_customer.return_value = 1
    jwt_generator = Mock()
    jwt_refresh_session = AsyncMock()
    use_case = google_authorization.CustomerGoogleAuthorizationUC(
        AsyncMock(), repository, jwt_generator, jwt_refresh_session,
    )

    await use_case.authorize(google_user)
    user = UserModel(
        id=1,
        email=google_user.email,
        username=repository.create_oauth_customer.await_args.kwargs["username"],
        status=UserStatusENUM.ACTIVE,
        role=UserRoleENUM.CUSTOMER,
        interests_onboarding_pending=False,
    )
    repository.get_by_oauth_identity.return_value = user
    await use_case.authorize(google_user.model_copy(update={"email": "new-address@example.org"}))
    assert not user.interests_onboarding_pending
    repository.get_by_email.assert_awaited_once_with(google_user.email, for_update=True)
    repository.create_oauth_customer.assert_awaited_once()
    repository.get_by_oauth_identity.assert_has_awaits([
        call(OAuthProviderENUM.GOOGLE, google_user.oauth_id),
        call(OAuthProviderENUM.GOOGLE, google_user.oauth_id),
    ])
    issued = [entry.kwargs["token_data"] for entry in jwt_generator.refresh_token.call_args_list]
    saved = [entry.kwargs for entry in jwt_refresh_session.create.await_args_list]
    assert [data.session_id for data in issued] == [session["session_id"] for session in saved]
    assert [data.jti for data in issued] == [session["jti"] for session in saved]
    assert issued[0].session_id != issued[1].session_id


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [UserStatusENUM.PENDING_VERIFICATION, UserStatusENUM.DISABLED])
@pytest.mark.parametrize("linked", [False, True])
async def test_google_rejects_existing_inactive_customer(status, linked):
    user = UserModel(
        id=1,
        email="reader@example.org",
        username="reader",
        status=status,
        role=UserRoleENUM.CUSTOMER,
        oauth_provider=OAuthProviderENUM.GOOGLE if linked else None,
        oauth_id="google-account" if linked else None,
    )
    repository = AsyncMock()
    repository.get_by_oauth_identity.return_value = user if linked else None
    repository.get_by_email.return_value = user
    jwt_generator = Mock()
    jwt_refresh_session = AsyncMock()
    use_case = google_authorization.CustomerGoogleAuthorizationUC(
        AsyncMock(), repository, jwt_generator, jwt_refresh_session,
    )
    request = CustomerOauthREQT(
        email=user.email, oauth_id="google-account",
    )

    with pytest.raises(CustomerNotActiveERR):
        await use_case.authorize(request)

    assert user.status == status
    if not linked:
        assert user.oauth_id is None
        assert user.oauth_provider is None
    repository.create_oauth_customer.assert_not_awaited()
    jwt_generator.refresh_token.assert_not_called()
    jwt_refresh_session.create.assert_not_awaited()
