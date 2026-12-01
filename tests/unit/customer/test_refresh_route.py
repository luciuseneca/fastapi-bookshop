from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI

from app.core.config.user.jwt.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from app.core.config.user.jwt.httponly_cookie import JWT_REFRESH_COOKIE_CONF
from app.core.config.user.jwt.refresh_session_time import jwt_refresh_session_time_conf
from app.core.config.user.jwt.router_urls import JWT_BASE_URL_CONF, JWT_REFRESH_URL_CONF
from app.core.error_handlers import register_error_handlers
from app.user.api.routers.token import jwt_router
from app.user.db.postgres.models import UserRoleENUM, UserStatusENUM
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.user.dto.jwt.refresh import JWTRefreshTokenDTO
from app.user.services.infrastructure.jwt import decode, encode
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.user.services.infrastructure.jwt.refresh_session import RefreshRotationResult
from app.user.services.usecase.jwt.refresh_update import JwtRefreshTokenUpdateUC


class RefreshProvider(Provider):
    refresh = from_context(JwtRefreshTokenUpdateUC, scope=Scope.APP)


@pytest.mark.asyncio
async def test_refresh_verifies_signature_once_and_stores_signed_jti(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(encode.settings.jwt, "algorithm", "RS256")
    monkeypatch.setattr(encode, "load_private_key", lambda: key)
    monkeypatch.setattr(decode, "load_public_key", key.public_key)

    generator = JWTGenerator()
    original = JWTRefreshTokenDTO(sub="42")
    token = generator.refresh_token(original)
    verify = Mock(wraps=decode.jwt.decode)
    monkeypatch.setattr(decode.jwt, "decode", verify)

    rotate = AsyncMock(return_value=RefreshRotationResult.ROTATED)
    user = SimpleNamespace(status=UserStatusENUM.ACTIVE, role=UserRoleENUM.CUSTOMER)
    usecase = JwtRefreshTokenUpdateUC(
        jwt_refresh_session=SimpleNamespace(rotate=rotate),
        jwt_generator=generator,
        user_repository=SimpleNamespace(get_by_id=AsyncMock(return_value=user)),
    )
    execute = AsyncMock(wraps=usecase.execute)
    monkeypatch.setattr(usecase, "execute", execute)
    app = FastAPI()
    app.include_router(jwt_router)
    register_error_handlers(app)
    container = make_async_container(RefreshProvider(), context={JwtRefreshTokenUpdateUC: usecase})
    setup_dishka(container, app)

    csrf = "csrf-test"
    refresh_cookie = JWT_REFRESH_COOKIE_CONF["key"]
    path = f"{JWT_BASE_URL_CONF}{JWT_REFRESH_URL_CONF}"

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://bookshop.test",
            cookies={refresh_cookie: token, CSRF_COOKIE_NAME: csrf},
        ) as client:
            csrf_rejected = await client.post(path)
            assert csrf_rejected.status_code == 403
            assert not csrf_rejected.headers.get_list("set-cookie")
            assert verify.call_count == 0
            execute.assert_not_awaited()

            response = await client.post(path, headers={CSRF_HEADER_NAME: csrf})
    finally:
        await container.close()

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert verify.call_count == 1
    execute.assert_awaited_once()
    claims = execute.await_args.args[0]
    assert isinstance(claims, CustomerAuthorizedDTO)
    assert claims.jti == original.jti

    successor = decode.jwt_decode_refresh(response.cookies[refresh_cookie])
    assert successor.jti != original.jti
    assert successor.session_id == original.session_id
    rotate.assert_awaited_once_with(
        user_id=original.sub,
        session_id=original.session_id,
        jti=original.jti,
        new_jti=successor.jti,
        ttl=jwt_refresh_session_time_conf(),
    )
