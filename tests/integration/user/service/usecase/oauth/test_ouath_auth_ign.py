import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.user.jwt.httponly_cookie import JWT_REFRESH_COOKIE_CONF
from app.core.config.user.oauth.router_urls import GOOGLE_CALLBACK_URL_CONF, OAUTH_BASE_URL_CONF
from app.core.error_handlers import register_error_handlers
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api.requests.customer.google_oauth import CustomerOauthREQT
from app.user.api.routers.ouath import oauth_router
from app.user.exception.customer.oauth import GoogleAccountSecurityERR, OAuthProviderMismatchERR
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.services.infrastructure.oauth.google.base import oauth
from app.user.db.postgres.models import OAuthProviderENUM, UserModel, UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.services.usecase.ouath.google_authorization import CustomerGoogleAuthorizationUC
from app.core.config.user.test.dto import user_google_test_conf

@pytest.mark.asyncio
async def test_google_auth_create_new_customer(
    customer_google_authorization_usecase,
    customer_repository,
    current_refresh_jti,
    customer_google_reqt,
):
    refresh_token = await customer_google_authorization_usecase.authorize(customer_google_reqt)

    payload = jwt_decode(refresh_token)

    user = await customer_repository.get_by_email(customer_google_reqt.email)

    assert user is not None
    assert user.oauth_provider == OAuthProviderENUM.GOOGLE
    assert user.oauth_id == customer_google_reqt.oauth_id
    assert user.username.startswith("google_")
    assert user.interests_onboarding_pending
    assert payload.sub == str(user.id)

    assert payload.session_id
    assert await current_refresh_jti(payload) == payload.jti


@pytest.mark.asyncio
async def test_google_auth_existing_google_customer_success(
    customer_google_authorization_usecase,
    google_customer_db,
    current_refresh_jti,
    customer_google_reqt,
):
    request = customer_google_reqt.model_copy(update={"email": "new-address@example.org"})
    refresh_token = await customer_google_authorization_usecase.authorize(request)

    payload = jwt_decode(refresh_token)

    assert payload.sub == str(google_customer_db.id)
    assert payload.session_id
    assert await current_refresh_jti(payload) == payload.jti


@pytest.mark.asyncio
async def test_google_auth_convert_local_customer_to_google(
    customer_google_authorization_usecase,
    customer_db,
    customer_repository,
):
    user_data = CustomerOauthREQT(
        email=customer_db.email,
        oauth_id=user_google_test_conf.oauth_id,
        hosted_domain=customer_db.email.rpartition("@")[2],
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
        oauth_id=user_google_test_conf.oauth_id,
    )

    with pytest.raises(OAuthProviderMismatchERR):
        await customer_google_authorization_usecase.authorize(user_data)


@pytest.mark.asyncio
async def test_google_auth_identity_is_scoped_to_provider(
    customer_google_authorization_usecase,
    github_customer_db,
    customer_repository,
    customer_google_reqt,
):
    request = customer_google_reqt.model_copy(update={"oauth_id": github_customer_db.oauth_id})

    refresh_token = await customer_google_authorization_usecase.authorize(request)

    google_customer = await customer_repository.get_by_email(request.email)
    assert google_customer.oauth_provider == OAuthProviderENUM.GOOGLE
    assert google_customer.oauth_id == github_customer_db.oauth_id
    assert jwt_decode(refresh_token).sub == str(google_customer.id)


@pytest.mark.asyncio
async def test_concurrent_google_logins_create_one_account(
    engine, setup_db, jwt_generator, jwt_refresh_session,
):
    subject = uuid4().hex
    first_request = CustomerOauthREQT(email=f"first-{subject}@example.org", oauth_id=subject)
    second_request = CustomerOauthREQT(email=f"second-{subject}@example.org", oauth_id=subject)

    async def authorize(request):
        async with AsyncSession(engine) as session:
            use_case = CustomerGoogleAuthorizationUC(
                SQLAlchemyTransaction(session),
                CustomerSQLAlchemyREPO(session),
                jwt_generator,
                jwt_refresh_session,
            )
            return jwt_decode(await use_case.authorize(request))

    first, second = await asyncio.wait_for(
        asyncio.gather(authorize(first_request), authorize(second_request)), timeout=10,
    )

    async with AsyncSession(engine) as session:
        users = await session.scalars(
            select(UserModel).where(
                UserModel.oauth_provider == OAuthProviderENUM.GOOGLE,
                UserModel.oauth_id == subject,
            )
        )
        user = users.one()
        assert first.sub == second.sub == str(user.id)
        assert first.session_id != second.session_id


class GoogleAuthorizationTestProvider(Provider):
    google_authorization = from_context(CustomerGoogleAuthorizationUC, scope=Scope.APP)


@pytest.mark.asyncio
async def test_google_callback_accepts_shared_names_and_only_sets_cookies_for_active_users(
    customer_google_authorization_usecase,
    google_customer_db,
    customer_repository,
    monkeypatch,
):
    google_customer_db.status = UserStatusENUM.DISABLED
    await customer_repository.save(google_customer_db)
    first_email, second_email = "first@example.org", "second@example.org"
    userinfo = [
        {"email": first_email, "sub": "first-google-account"},
        {"email": second_email, "sub": "second-google-account"},
        {"email": google_customer_db.email, "sub": google_customer_db.oauth_id},
    ]
    monkeypatch.setattr(oauth.google, "authorize_access_token", AsyncMock(side_effect=[
        {"userinfo": {**profile, "email_verified": True, "name": "Same Name"}}
        for profile in userinfo
    ]))
    app = FastAPI()
    app.include_router(oauth_router, prefix="/api")
    register_error_handlers(app)
    container = make_async_container(
        GoogleAuthorizationTestProvider(),
        context={CustomerGoogleAuthorizationUC: customer_google_authorization_usecase},
    )
    setup_dishka(container, app)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            callback = f"/api{OAUTH_BASE_URL_CONF}{GOOGLE_CALLBACK_URL_CONF}"
            for _ in range(2):
                response = await client.get(callback)
                assert response.status_code == 307
                assert JWT_REFRESH_COOKIE_CONF["key"] in response.cookies

            disabled_response = await client.get(callback)
            assert disabled_response.status_code == 400
            assert "set-cookie" not in disabled_response.headers
    finally:
        await container.close()

    first = await customer_repository.get_by_email(first_email)
    second = await customer_repository.get_by_email(second_email)
    assert first.username != second.username
