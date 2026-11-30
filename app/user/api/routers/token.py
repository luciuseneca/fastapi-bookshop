from dishka import FromDishka
from fastapi import (
    APIRouter,
    Depends,
    Request,
    Response,
    status,
)
from app.core.exception_handler import exception_handler
from app.user.api.cookies import clear_auth_cookies, set_auth_cookies
from app.user.api.dependencies import csrf_protect, get_jwt_refresh_cookie
from app.user.api.responses.jwt.access import JwtAccessTokenRESP
from app.user.exception.jwt.invalid import JwtInvalidERR, JwtInvalidFormatERR
from app.user.exception.jwt.replay_detected import JwtRefreshReplayDetectedERR
from dishka.integrations.fastapi import inject
from app.user.services.usecase.jwt.refresh_update import JwtRefreshTokenUpdateUC
from app.core.config.user.jwt.router_urls import JWT_BASE_URL_CONF, JWT_REFRESH_URL_CONF

jwt_router = APIRouter(
    prefix=JWT_BASE_URL_CONF,
    tags=["🔰 JWT Токены"],
)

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
    refresh_token: str | None = Depends(get_jwt_refresh_cookie),
    _: None = Depends(csrf_protect),
):
    try:
        if not refresh_token:
            raise JwtInvalidERR()
        new_access_token, new_refresh_token = await update_jwt_refresh.execute(refresh_token)
    except (JwtInvalidERR, JwtInvalidFormatERR, JwtRefreshReplayDetectedERR) as exc:
        error_response = await exception_handler(request, exc)
        clear_auth_cookies(error_response)
        return error_response

    set_auth_cookies(response, new_refresh_token)

    return JwtAccessTokenRESP(access_token=new_access_token)
