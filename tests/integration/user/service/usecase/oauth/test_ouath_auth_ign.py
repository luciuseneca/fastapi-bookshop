import pytest
from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.exception.customer.oauth import GoogleAccountSecurityERR, OAuthProviderMismatchERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.db.postgres.models import OAuthProviderENUM
from app.core.config.user.test.dto import user_google_test_conf

@pytest.mark.asyncio
async def test_google_auth_create_new_customer(
    customer_google_authorization_usecase,
    customer_repository,
    jwt_refresh_session,
    customer_google_reqt,
):
    refresh_token = await customer_google_authorization_usecase.authorize(customer_google_reqt)

    payload = jwt_decode(refresh_token)

    user = await customer_repository.get_by_email(customer_google_reqt.email)

    assert user is not None
    assert user.oauth_provider == OAuthProviderENUM.GOOGLE
    assert user.oauth_id == customer_google_reqt.oauth_id
    assert payload.sub == str(user.id)

    refresh_session_exists = await jwt_refresh_session.is_exists(payload.jti)

    assert refresh_session_exists is True


@pytest.mark.asyncio
async def test_google_auth_existing_google_customer_success(
    customer_google_authorization_usecase,
    google_customer_db,
    jwt_refresh_session,
    customer_google_reqt,
):
    refresh_token = await customer_google_authorization_usecase.authorize(customer_google_reqt)

    payload = jwt_decode(refresh_token)

    session_exists = await jwt_refresh_session.is_exists(payload.jti)

    assert session_exists is True


@pytest.mark.asyncio
async def test_google_auth_convert_local_customer_to_google(
    customer_google_authorization_usecase,
    customer_db,
    customer_repository,
):
    user_data = CustomerOauthREQT(
        email=customer_db.email,
        username=customer_db.username,
        oauth_id=user_google_test_conf.oauth_id,
    )

    await customer_google_authorization_usecase.authorize(user_data)
    
    updated_user = await customer_repository.get_by_email(user_data.email)
    assert updated_user.oauth_id == user_google_test_conf.oauth_id


@pytest.mark.asyncio
async def test_google_auth_invalid_oauth_id(
    customer_google_authorization_usecase,
    google_customer_db,
):
    user_data = CustomerOauthREQT(
        email=google_customer_db.email,
        username=google_customer_db.username,
        oauth_id="wrong-google-id",
    )

    with pytest.raises(GoogleAccountSecurityERR):
        await customer_google_authorization_usecase.authorize(user_data)


@pytest.mark.asyncio
async def test_google_auth_provider_mismatch(
    customer_google_authorization_usecase,
    github_customer_db,
):
    user_data = CustomerOauthREQT(
        email=github_customer_db.email,
        username=github_customer_db.username,
        oauth_id=user_google_test_conf.oauth_id,
    )

    with pytest.raises(OAuthProviderMismatchERR):
        await customer_google_authorization_usecase.authorize(user_data)
