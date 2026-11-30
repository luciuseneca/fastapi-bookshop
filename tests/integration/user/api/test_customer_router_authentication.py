from unittest.mock import AsyncMock

import pytest
from dishka import Provider, Scope, from_context, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI, status
from httpx import ASGITransport, AsyncClient

from app.core.config.base import get_settings
from app.core.error_handlers import register_error_handlers
from app.user.api.routers.customer import customer_router
from app.user.services.usecase.customer.authentication import CustomerAuthenticationUC
from app.user.services.usecase.customer.authorization import CustomerAuthorizationUC


class CustomerAuthTestProvider(Provider):
    authentication = from_context(CustomerAuthenticationUC, scope=Scope.APP)
    authorization = from_context(CustomerAuthorizationUC, scope=Scope.APP)


@pytest.mark.asyncio
async def test_login_router_confirms_otp_once(
    customer_authentication_usecase, customer_authorization_usecase,
    customer_login_reqt, customer_db, monkeypatch,
):
    queue = AsyncMock()
    monkeypatch.setattr(
        "app.user.services.usecase.customer.authentication.send_otp_email.kiq", queue,
    )
    prefix = get_settings().api.prefix
    app = FastAPI()
    app.include_router(customer_router, prefix=prefix)
    register_error_handlers(app)
    container = make_async_container(
        CustomerAuthTestProvider(),
        context={
            CustomerAuthenticationUC: customer_authentication_usecase,
            CustomerAuthorizationUC: customer_authorization_usecase,
        },
    )
    setup_dishka(container, app)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            path = f"{prefix}/users/login"
            credentials = customer_login_reqt.model_dump()
            issued = await client.post(path, json=credentials)
            assert issued.status_code == status.HTTP_200_OK
            duplicate = await client.post(path, json=credentials)
            assert duplicate.status_code == status.HTTP_409_CONFLICT
            queue.assert_awaited_once()
            confirmation = {
                "session_id": issued.json()["session_id"],
                "otp": queue.await_args.args[1],
            }

            wrong_purpose = await client.post(f"{prefix}/users/register/verify", json=confirmation)
            assert wrong_purpose.status_code == status.HTTP_400_BAD_REQUEST
            confirmed = await client.post(f"{path}/verify", json=confirmation)
            assert confirmed.status_code == status.HTTP_200_OK
            assert confirmed.json()["access_token"]
            replayed = await client.post(f"{path}/verify", json=confirmation)
            assert replayed.status_code == status.HTTP_400_BAD_REQUEST
    finally:
        await container.close()
