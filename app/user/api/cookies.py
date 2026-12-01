import secrets

from fastapi import Response

from app.core.config.user.jwt.csrf import CSRF_COOKIE_CONF
from app.core.config.user.jwt.httponly_cookie import JWT_REFRESH_COOKIE_CONF


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def set_auth_cookies(response: Response, refresh_token: str) -> str:
    """Ставит httponly refresh-cookie и парный CSRF-cookie (double-submit).

    Вызывать везде, где выдаётся новый refresh-токен (вход, подтверждение
    регистрации, refresh, oauth), чтобы фронтенд всегда имел актуальный
    CSRF-токен для последующих cookie-эндпоинтов. Возвращает выданный токен.
    """
    response.set_cookie(**JWT_REFRESH_COOKIE_CONF, value=refresh_token)

    csrf_token = generate_csrf_token()
    response.set_cookie(**CSRF_COOKIE_CONF, value=csrf_token)

    return csrf_token


def clear_auth_cookies(response: Response) -> None:
    """Снимает refresh- и CSRF-cookie при выходе."""
    for cookie in (JWT_REFRESH_COOKIE_CONF, CSRF_COOKIE_CONF):
        response.delete_cookie(
            key=cookie["key"],
            path=cookie["path"],
            secure=cookie["secure"],
            httponly=cookie["httponly"],
            samesite=cookie["samesite"],
        )
