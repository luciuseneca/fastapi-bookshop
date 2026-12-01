from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import (
    APIRouter,
    Depends,
    Request,
    Response,
    status,
)

from app.core.config.user.jwt.router_urls import JWT_BASE_URL_CONF, JWT_REFRESH_URL_CONF
from app.core.exception_handler import exception_handler
from app.user.api.cookies import clear_auth_cookies, set_auth_cookies
from app.user.api.dependencies import csrf_protect, get_jwt_refresh_cookie
from app.user.api.responses.jwt.access import JwtAccessTokenRESP
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.user.exception.jwt.invalid import JwtInvalidERR, JwtInvalidFormatERR
from app.user.exception.jwt.replay_detected import JwtRefreshReplayDetectedERR
from app.user.services.infrastructure.jwt.decode import jwt_decode_refresh
from app.user.services.usecase.jwt.refresh_update import JwtRefreshTokenUpdateUC

jwt_router = APIRouter(
    prefix=JWT_BASE_URL_CONF,
    tags=["🔰 JWT Токены"],
)


async def _refresh_error_response(
    request: Request,
    exc: JwtInvalidERR | JwtInvalidFormatERR | JwtRefreshReplayDetectedERR,
) -> Response:
    response = await exception_handler(request, exc)
    clear_auth_cookies(response)
    return response


async def _verified_refresh_payload(
    request: Request,
    _: None = Depends(csrf_protect),
    refresh_token: str | None = Depends(get_jwt_refresh_cookie),
) -> CustomerAuthorizedDTO | Response:
    try:
        if not refresh_token:
            raise JwtInvalidERR()
        return jwt_decode_refresh(refresh_token)
    except (JwtInvalidERR, JwtInvalidFormatERR) as exc:
        # Keep cookie cleanup on refresh failures after the CSRF check.
        return await _refresh_error_response(request, exc)


@jwt_router.post(
    JWT_REFRESH_URL_CONF,
    summary="Обновить Refresh Токен",
    status_code=status.HTTP_200_OK,
)
@inject
async def update_refresh_token_router(
    request: Request,
    response: Response,
    update_jwt_refresh: FromDishka[JwtRefreshTokenUpdateUC],
    payload: CustomerAuthorizedDTO | Response = Depends(_verified_refresh_payload),
):
    if isinstance(payload, Response):
        return payload

    try:
        new_access_token, new_refresh_token = await update_jwt_refresh.execute(payload)
    except (JwtInvalidERR, JwtRefreshReplayDetectedERR) as exc:
        return await _refresh_error_response(request, exc)

    set_auth_cookies(response, new_refresh_token)

    return JwtAccessTokenRESP(access_token=new_access_token)
