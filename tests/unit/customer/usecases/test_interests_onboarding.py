from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.db.postgres.models import UserModel
from app.user.dto.otp.base import OtpDTO
from app.user.services.usecase.customer.authorization import CustomerAuthorizationUC
from app.user.services.usecase.ouath import google_authorization


@pytest.mark.asyncio
async def test_signup_schedules_interests_once_and_returning_email_login_preserves_skip(monkeypatch):
    user = UserModel(
        id=1, email="reader@example.org", username="reader", is_active=False,
        interests_onboarding_pending=False,
    )
    otp = OtpDTO(owner=user.email, code="123456", ttl=60, session_id=uuid4())
    repository = AsyncMock()
    repository.get_by_email.return_value = user
    repository.get_by_email_and_active.return_value = user
    otp_auth_session = AsyncMock()
    otp_auth_session.get.return_value = otp
    use_case = CustomerAuthorizationUC(
        AsyncMock(), repository, otp_auth_session, AsyncMock(), Mock(), Mock(),
    )
    monkeypatch.setattr(use_case, "_jwt_tokens", AsyncMock())
    request = CustomerAuthConfirmREQT(session_id=otp.session_id, otp=otp.code)

    await use_case.register_confirm(request)
    repository.save.assert_awaited_once_with(user)
    assert user.is_active
    assert user.interests_onboarding_pending

    user.interests_onboarding_pending = False
    await use_case.login_confirm(request)
    assert not user.interests_onboarding_pending


@pytest.mark.asyncio
async def test_google_schedules_interests_for_new_account_only(monkeypatch):
    google_user = CustomerOauthREQT(
        email="google-reader@example.org", oauth_id="google-account", username="google-reader",
    )
    repository = AsyncMock()
    repository.get_by_email.return_value = None

    async def save(user):
        user.id = 1
        return user

    repository.save.side_effect = save
    monkeypatch.setattr(google_authorization, "jwt_decode", Mock())
    use_case = google_authorization.CustomerGoogleAuthorizationUC(
        AsyncMock(), repository, Mock(), AsyncMock(),
    )

    await use_case.authorize(google_user)
    user = repository.save.await_args.args[0]
    assert user.interests_onboarding_pending

    user.interests_onboarding_pending = False
    repository.get_by_email.return_value = user
    await use_case.authorize(google_user)
    assert not user.interests_onboarding_pending
    repository.save.assert_awaited_once()
