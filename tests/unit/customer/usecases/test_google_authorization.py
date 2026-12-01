from unittest.mock import AsyncMock, Mock

import pytest

from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.db.postgres.models import OAuthProviderENUM, UserModel, UserRoleENUM, UserStatusENUM
from app.user.exception.customer.oauth import GoogleAccountSecurityERR
from app.user.services.usecase.ouath.google_authorization import CustomerGoogleAuthorizationUC


@pytest.fixture
def google_authorization():
    repository = AsyncMock()
    repository.get_by_email.return_value = None
    repository.get_by_oauth_identity.return_value = None
    jwt_generator = Mock()
    refresh_session = AsyncMock()
    use_case = CustomerGoogleAuthorizationUC(
        AsyncMock(), repository, jwt_generator, refresh_session,
    )
    return use_case, repository, jwt_generator, refresh_session


@pytest.mark.asyncio
async def test_google_preserves_local_account_with_third_party_email(google_authorization):
    use_case, repository, jwt_generator, refresh_session = google_authorization
    local_user = UserModel(
        id=12,
        email="reader@example.org",
        username="reader",
        role=UserRoleENUM.CUSTOMER,
        status=UserStatusENUM.ACTIVE,
    )
    repository.get_by_email.return_value = local_user

    with pytest.raises(GoogleAccountSecurityERR):
        await use_case.authorize(CustomerOauthREQT(email=local_user.email, oauth_id="google-account"))

    assert local_user.oauth_provider is None
    assert local_user.oauth_id is None
    jwt_generator.refresh_token.assert_not_called()
    refresh_session.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_google_uses_concurrent_insert_winner(google_authorization):
    use_case, repository, jwt_generator, refresh_session = google_authorization
    winner = UserModel(
        id=12,
        email="reader@example.org",
        username="reader",
        role=UserRoleENUM.CUSTOMER,
        status=UserStatusENUM.ACTIVE,
        oauth_provider=OAuthProviderENUM.GOOGLE,
        oauth_id="google-account",
    )
    repository.get_by_oauth_identity.side_effect = [None, winner]
    repository.create_oauth_customer.return_value = None

    await use_case.authorize(CustomerOauthREQT(email="another@example.org", oauth_id=winner.oauth_id))

    repository.create_oauth_customer.assert_awaited_once()
    assert jwt_generator.refresh_token.call_args.kwargs["token_data"].sub == str(winner.id)
    assert refresh_session.create.await_args.kwargs["user_id"] == str(winner.id)


@pytest.mark.asyncio
async def test_google_generates_another_username_after_collision(google_authorization):
    use_case, repository, _, _ = google_authorization
    repository.create_oauth_customer.side_effect = [None, 42]

    await use_case.authorize(CustomerOauthREQT(email="reader@example.org", oauth_id="google-account"))

    first_insert, second_insert = repository.create_oauth_customer.await_args_list
    assert first_insert.kwargs["username"] != second_insert.kwargs["username"]


@pytest.mark.asyncio
async def test_google_customer_login_refuses_a_staff_identity(google_authorization):
    use_case, repository, jwt_generator, refresh_session = google_authorization
    staff_user = UserModel(
        id=12,
        email="staff@example.org",
        username="staff",
        role=UserRoleENUM.ADMIN,
        status=UserStatusENUM.ACTIVE,
        oauth_provider=OAuthProviderENUM.GOOGLE,
        oauth_id="staff-google-account",
    )
    repository.get_by_oauth_identity.return_value = staff_user

    with pytest.raises(GoogleAccountSecurityERR):
        await use_case.authorize(CustomerOauthREQT(email=staff_user.email, oauth_id=staff_user.oauth_id))

    repository.get_by_email.assert_not_awaited()
    jwt_generator.refresh_token.assert_not_called()
    refresh_session.create.assert_not_awaited()
