from typing import Annotated
from uuid import UUID

from dishka import FromDishka
from fastapi import (
    APIRouter,
    Depends,
    Header,
    Request,
    Response,
    status,
)
from app.user.api.cookies import clear_auth_cookies, set_auth_cookies
from app.user.api.dependencies import auth_customer, csrf_protect, get_jwt_refresh_cookie
from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT, CustomerAuthorizedREQT
from app.user.api.requests.customer.interests import CustomerInterestsREQT
from app.user.api.requests.customer.login import CustomerLoginREQT
from app.user.api.responses.jwt.access import JwtAccessTokenRESP
from app.user.api.requests.customer.register import CustomerRegisterREQT
from dishka.integrations.fastapi import inject
from app.user.db.qdrant.collections.customer_reco_profile import CustomerRecoProfileQdrantCollection
from app.user.dto.customer.interests import CustomerInterestsDTO
from app.user.exception.jwt.invalid import JwtInvalidERR
from app.user.services.usecase.customer.authentication import CustomerAuthenticationUC
from app.user.services.usecase.customer.authorization import CustomerAuthorizationUC
from app.user.services.usecase.customer.interests import CustomerInterestsUC
from app.user.services.usecase.customer.logout import CustomerLogoutUC
from app.user.api.responses.customer.succes_otp_send import succes_otp_sending_to_email_resp
from app.core.config.user.customer.router_urls import (
    USER_BASE_URL_CONF,
    CUSTOMER_LOGIN_URL_CONF,
    CUSTOMER_LOGIN_VERIFY_URL_CONF,
    CUSTOMER_LOGOUT_ALL_URL_CONF,
    CUSTOMER_LOGOUT_URL_CONF,
    CUSTOMER_REGISTER_URL_CONF,
    CUSTOMER_REGISTER_VERIFY_URL_CONF,
)

customer_router = APIRouter(
    prefix=USER_BASE_URL_CONF,
    tags=["👨‍💻 Пользователи"],
)


@customer_router.get("/me/interests", summary="Получить читательские интересы")
@inject
async def get_customer_interests(
    interests: FromDishka[CustomerInterestsUC],
    customer: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CustomerInterestsDTO:
    return await interests.get(customer.sub)


@customer_router.put(
    "/me/interests",
    summary="Сохранить читательские интересы",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def update_customer_interests(
    request: CustomerInterestsREQT,
    interests: FromDishka[CustomerInterestsUC],
    customer: CustomerAuthorizedREQT = Depends(auth_customer),
) -> None:
    await interests.replace(customer.sub, request.category_ids)


@customer_router.post(
    "/me/interests/skip",
    summary="Пропустить первый выбор интересов",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def skip_customer_interests(
    interests: FromDishka[CustomerInterestsUC],
    customer: CustomerAuthorizedREQT = Depends(auth_customer),
) -> None:
    await interests.skip(customer.sub)


@customer_router.post(
    CUSTOMER_REGISTER_URL_CONF,
    name="register_user_router",
    summary="Регистрация Пользователя",
    status_code=status.HTTP_201_CREATED,
)
@inject
async def register_customer_router(
    user_data: CustomerRegisterREQT,
    user_authentication: FromDishka[CustomerAuthenticationUC],
    idempotency_key: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
):
    attempt = await user_authentication.register(user_data, idempotency_key)
    return succes_otp_sending_to_email_resp(attempt)


@customer_router.post(
    CUSTOMER_LOGIN_URL_CONF,
    name="login_user_router",
    summary="Вход Пользователя",
    status_code=status.HTTP_200_OK,
)
@inject
async def login_customer_router(
    user_data: CustomerLoginREQT,
    user_authentication: FromDishka[CustomerAuthenticationUC],
    idempotency_key: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
):
    attempt = await user_authentication.login(user_data, idempotency_key)
    return succes_otp_sending_to_email_resp(attempt)


@customer_router.post(
    CUSTOMER_LOGIN_VERIFY_URL_CONF,
    name="user_login_confirm_router",
    summary="Подтвердить Вход",
    status_code=status.HTTP_200_OK,
)
@inject
async def customer_login_confirm_router(
    user_data: CustomerAuthConfirmREQT,
    response: Response,
    user_authorization: FromDishka[CustomerAuthorizationUC],
):
    jwt = await user_authorization.login_confirm(
        user_data
    )

    set_auth_cookies(response, jwt.refresh_token)
    return JwtAccessTokenRESP(access_token=jwt.access_token)


@customer_router.post(
    CUSTOMER_REGISTER_VERIFY_URL_CONF,
    name="user_register_confirm_router",
    summary="Подтвердить Регистрацию",
    status_code=status.HTTP_200_OK,
)
@inject
async def customer_register_confirm_router(
    user_data: CustomerAuthConfirmREQT,
    response: Response,
    user_authorization: FromDishka[CustomerAuthorizationUC],
):
    jwt = await user_authorization.register_confirm(
        user_data
    )

    set_auth_cookies(response, jwt.refresh_token)
    return JwtAccessTokenRESP(access_token=jwt.access_token)


@customer_router.post(
    CUSTOMER_LOGOUT_URL_CONF,
    name="user_logout_router",
    summary="Выход Из Аккаунта",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def customer_logout_router(
    request: Request,
    user_logout: FromDishka[CustomerLogoutUC],
    refresh_token: str | None = Depends(get_jwt_refresh_cookie),
) -> Response:
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    if refresh_token is None:
        return response

    csrf_protect(request)
    await user_logout.from_device(refresh_token)

    clear_auth_cookies(response)
    return response


@customer_router.post(
    CUSTOMER_LOGOUT_ALL_URL_CONF,
    name="user_logout_all_sessions_router",
    summary="Выход Со Всех Устройств",
    status_code=status.HTTP_204_NO_CONTENT,
)
@inject
async def customer_logout_all_sessions_router(
    user_logout: FromDishka[CustomerLogoutUC],
    refresh_token: str | None = Depends(get_jwt_refresh_cookie),
    _: None = Depends(csrf_protect),
) -> Response:
    if not refresh_token:
        raise JwtInvalidERR()

    await user_logout.from_all_devices(refresh_token)

    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_auth_cookies(response)
    return response


@customer_router.post("/qdrant/init/collection")
@inject
async def create_collect(customer_reco_profile_qdrant_collection: FromDishka[CustomerRecoProfileQdrantCollection]):
    await customer_reco_profile_qdrant_collection.init_collection()

    return {
        "status": "done"
    }
