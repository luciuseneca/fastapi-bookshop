from http.cookies import SimpleCookie

import httpx
import pytest
import pytest_asyncio
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI, status

from app.core.config.base import get_settings
from app.core.config.user.jwt.csrf import CSRF_COOKIE_CONF, CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from app.core.config.user.jwt.httponly_cookie import JWT_REFRESH_COOKIE_CONF
from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER
from app.core.error_handlers import register_error_handlers
from app.user.api.routers.customer import customer_router
from app.user.api.routers.token import jwt_router
from app.user.dto.jwt.access import JWTAccessTokenDTO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.services.usecase.customer.logout import CustomerLogoutUC
from app.user.services.usecase.jwt.refresh_update import JwtRefreshTokenUpdateUC

HOST = "bookshop.test"
PREFIX = get_settings().api.prefix
REFRESH_PATH = f"{PREFIX}/users/token/refresh"
LOGOUT_PATH = f"{PREFIX}/users/logout"
REFRESH_COOKIE = JWT_REFRESH_COOKIE_CONF["key"]


def set_cookies(client, token):
    if token is not None:
        client.cookies.set(REFRESH_COOKIE, token, domain=HOST, path=JWT_REFRESH_COOKIE_CONF["path"])
    client.cookies.set(CSRF_COOKIE_NAME, "csrf-test", domain=HOST)


def csrf_headers(client):
    return {CSRF_HEADER_NAME: client.cookies[CSRF_COOKIE_NAME]}


def assert_auth_cookies_cleared(response, client):
    cookies = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        cookies.load(header)
    for config in (JWT_REFRESH_COOKIE_CONF, CSRF_COOKIE_CONF):
        name = config["key"]
        assert cookies[name]["max-age"] == "0"
        assert cookies[name]["path"] == config["path"]
        assert name not in client.cookies


class RefreshTestProvider(Provider):
    refresh = from_context(JwtRefreshTokenUpdateUC, scope=Scope.APP)
    logout = from_context(CustomerLogoutUC, scope=Scope.APP)


class DropFirstResponse(httpx.ASGITransport):
    drop_response = True

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        if self.drop_response:
            self.drop_response = False
            assert response.status_code == status.HTTP_200_OK
            await response.aclose()
            raise httpx.ReadError("Response lost after refresh", request=request)
        return response


@pytest_asyncio.fixture
async def auth_app(jwt_refresh_update_usecase, customer_logout_usecase):
    app = FastAPI()
    app.include_router(jwt_router, prefix=PREFIX)
    app.include_router(customer_router, prefix=PREFIX)
    register_error_handlers(app)
    container = make_async_container(
        RefreshTestProvider(),
        context={
            JwtRefreshTokenUpdateUC: jwt_refresh_update_usecase,
            CustomerLogoutUC: customer_logout_usecase,
        },
    )
    setup_dishka(container, app)

    try:
        yield app
    finally:
        await container.close()


@pytest_asyncio.fixture
async def auth_client(auth_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=auth_app), base_url=f"http://{HOST}",
    ) as client:
        yield client


@pytest.mark.asyncio
async def test_lost_refresh_response_revokes_only_one_session(
    auth_app, auth_client, start_refresh_session, customer_db,
):
    user_id = str(customer_db.id)
    refresh = await start_refresh_session(user_id)
    other_refresh = await start_refresh_session(user_id)

    async with httpx.AsyncClient(
        transport=DropFirstResponse(app=auth_app), base_url=f"http://{HOST}",
    ) as client:
        set_cookies(client, refresh)
        with pytest.raises(httpx.ReadError):
            await client.post(REFRESH_PATH, headers=csrf_headers(client))

        repeated = await client.post(REFRESH_PATH, headers=csrf_headers(client))
        assert repeated.status_code == status.HTTP_401_UNAUTHORIZED
        assert repeated.json()["detail"] == "refresh token replay detected"
        assert_auth_cookies_cleared(repeated, client)

    set_cookies(auth_client, other_refresh)
    csrf_rejected = await auth_client.post(REFRESH_PATH)
    assert csrf_rejected.status_code == status.HTTP_403_FORBIDDEN
    assert "set-cookie" not in csrf_rejected.headers

    rotated = await auth_client.post(REFRESH_PATH, headers=csrf_headers(auth_client))
    assert rotated.status_code == status.HTTP_200_OK
    assert rotated.json()["access_token"]
    assert jwt_decode(auth_client.cookies[REFRESH_COOKIE]).session_id == jwt_decode(other_refresh).session_id


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "invalid-token", "invalid.jwt.token"])
async def test_invalid_refresh_clears_cookies(auth_client, token):
    set_cookies(auth_client, token)
    response = await auth_client.post(REFRESH_PATH, headers=csrf_headers(auth_client))
    expected_status = status.HTTP_401_UNAUTHORIZED if token == "invalid-token" else status.HTTP_403_FORBIDDEN
    assert response.status_code == expected_status
    assert_auth_cookies_cleared(response, auth_client)


@pytest.mark.asyncio
async def test_access_token_is_rejected_by_refresh(
    auth_client, jwt_generator, start_refresh_session, customer_db,
):
    user_id = str(customer_db.id)
    active = await start_refresh_session(user_id)
    access = jwt_generator.access_token(JWTAccessTokenDTO(sub=user_id, role=AUTHORIZED_CUSTOMER))
    set_cookies(auth_client, access)

    response = await auth_client.post(REFRESH_PATH, headers=csrf_headers(auth_client))

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert_auth_cookies_cleared(response, auth_client)

    set_cookies(auth_client, active)
    rotated = await auth_client.post(REFRESH_PATH, headers=csrf_headers(auth_client))
    assert rotated.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_local_logout_can_be_repeated(
    auth_client, start_refresh_session, current_refresh_jti, customer_db,
):
    user_id = str(customer_db.id)
    refresh = await start_refresh_session(user_id)
    active = jwt_decode(refresh)
    other = jwt_decode(await start_refresh_session(user_id))
    set_cookies(auth_client, refresh)

    csrf_rejected = await auth_client.post(LOGOUT_PATH)
    assert csrf_rejected.status_code == status.HTTP_403_FORBIDDEN
    assert "set-cookie" not in csrf_rejected.headers
    assert await current_refresh_jti(active) == active.jti

    for _ in range(2):
        response = await auth_client.post(LOGOUT_PATH, headers=csrf_headers(auth_client))
        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert response.content == b""
        assert_auth_cookies_cleared(response, auth_client)
        assert await current_refresh_jti(active) is None
        set_cookies(auth_client, refresh)

    stale_refresh = await auth_client.post(REFRESH_PATH, headers=csrf_headers(auth_client))
    assert stale_refresh.status_code == status.HTTP_403_FORBIDDEN
    assert_auth_cookies_cleared(stale_refresh, auth_client)
    already_logged_out = await auth_client.post(LOGOUT_PATH)
    assert already_logged_out.status_code == status.HTTP_204_NO_CONTENT
    assert "set-cookie" not in already_logged_out.headers
    assert await current_refresh_jti(other) == other.jti


@pytest.mark.asyncio
async def test_local_logout_clears_an_expired_cookie(auth_client, jwt_generator, customer_db):
    token = jwt_generator.refresh_token(JWTRefreshTokenDTO(sub=str(customer_db.id)), expires_days=-1)
    set_cookies(auth_client, token)

    response = await auth_client.post(LOGOUT_PATH, headers=csrf_headers(auth_client))

    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert_auth_cookies_cleared(response, auth_client)


@pytest.mark.asyncio
async def test_logout_all_requires_a_live_session(
    auth_client, start_refresh_session, current_refresh_jti, customer_db,
):
    user_id = str(customer_db.id)
    refresh = await start_refresh_session(user_id)
    other_refresh = await start_refresh_session(user_id)
    other = jwt_decode(other_refresh)
    set_cookies(auth_client, refresh)

    logged_out = await auth_client.post(LOGOUT_PATH, headers=csrf_headers(auth_client))
    assert logged_out.status_code == status.HTTP_204_NO_CONTENT

    set_cookies(auth_client, refresh)
    rejected = await auth_client.post(f"{LOGOUT_PATH}/all", headers=csrf_headers(auth_client))
    assert rejected.status_code == status.HTTP_403_FORBIDDEN
    assert await current_refresh_jti(other) == other.jti

    set_cookies(auth_client, other_refresh)
    logged_out_all = await auth_client.post(f"{LOGOUT_PATH}/all", headers=csrf_headers(auth_client))
    assert logged_out_all.status_code == status.HTTP_204_NO_CONTENT
    assert_auth_cookies_cleared(logged_out_all, auth_client)
    assert await current_refresh_jti(other) is None
