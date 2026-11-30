import httpx
import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI, status

from app.core.config.base import get_settings
from app.core.config.user.jwt.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from app.core.config.user.jwt.httponly_cookie import JWT_REFRESH_COOKIE_CONF
from app.core.error_handlers import register_error_handlers
from app.user.api.routers.customer import customer_router
from app.user.api.routers.token import jwt_router
from app.user.services.infrastructure.jwt.decode import jwt_decode
from app.user.services.usecase.customer.logout import CustomerLogoutUC
from app.user.services.usecase.jwt.refresh_update import JwtRefreshTokenUpdateUC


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


@pytest.mark.asyncio
async def test_lost_refresh_response_revokes_only_one_session(
    jwt_refresh_update_usecase, customer_logout_usecase, start_refresh_session, customer_db,
):
    settings = get_settings()
    app = FastAPI()
    app.include_router(jwt_router, prefix=settings.api.prefix)
    app.include_router(customer_router, prefix=settings.api.prefix)
    register_error_handlers(app)
    container = make_async_container(
        RefreshTestProvider(),
        context={
            JwtRefreshTokenUpdateUC: jwt_refresh_update_usecase,
            CustomerLogoutUC: customer_logout_usecase,
        },
    )
    setup_dishka(container, app)

    host = "bookshop.test"
    refresh_path = f"{settings.api.prefix}/users/token/refresh"
    logout_path = f"{settings.api.prefix}/users/logout"
    refresh_cookie = settings.jwt.refresh_token_field

    def set_cookies(client, token):
        client.cookies.set(refresh_cookie, token, domain=host, path=JWT_REFRESH_COOKIE_CONF["path"])
        client.cookies.set(CSRF_COOKIE_NAME, "csrf-test", domain=host)

    def csrf_headers(client):
        return {CSRF_HEADER_NAME: client.cookies[CSRF_COOKIE_NAME]}

    try:
        user_id = str(customer_db.id)
        refresh = await start_refresh_session(user_id)
        other_refresh = await start_refresh_session(user_id)

        async with httpx.AsyncClient(
            transport=DropFirstResponse(app=app), base_url=f"http://{host}",
        ) as client:
            set_cookies(client, refresh)
            with pytest.raises(httpx.ReadError):
                await client.post(refresh_path, headers=csrf_headers(client))

            repeated = await client.post(refresh_path, headers=csrf_headers(client))
            assert repeated.status_code == status.HTTP_401_UNAUTHORIZED
            assert repeated.json()["detail"] == "refresh token replay detected"
            assert "set-cookie" not in repeated.headers

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=f"http://{host}",
        ) as client:
            set_cookies(client, other_refresh)
            csrf_rejected = await client.post(refresh_path)
            assert csrf_rejected.status_code == status.HTTP_403_FORBIDDEN

            rotated = await client.post(refresh_path, headers=csrf_headers(client))
            assert rotated.status_code == status.HTTP_200_OK
            assert rotated.json()["access_token"]
            assert jwt_decode(client.cookies[refresh_cookie]).session_id == jwt_decode(other_refresh).session_id

            logged_out = await client.post(logout_path, headers=csrf_headers(client))
            assert logged_out.status_code == status.HTTP_204_NO_CONTENT
            assert refresh_cookie not in client.cookies
            assert CSRF_COOKIE_NAME not in client.cookies
    finally:
        await container.close()
