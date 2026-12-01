from unittest.mock import AsyncMock
from uuid import uuid4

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
    customer_login_reqt, customer_db, otp_auth_session, monkeypatch,
):
    published_codes = []

    async def publish(session_id):
        published_codes.append(await otp_auth_session.get(session_id))
        if len(published_codes) == 1:
            raise RuntimeError("publisher response lost")

    queue = AsyncMock(side_effect=publish)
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
            headers = {"Idempotency-Key": str(uuid4())}
            failed = await client.post(path, json=credentials, headers=headers)
            assert failed.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
            assert failed.json()["error_code"] == "otp_delivery_unavailable"
            assert failed.headers["Retry-After"] == "1"

            issued = await client.post(path, json=credentials, headers=headers)
            assert issued.status_code == status.HTTP_200_OK
            assert issued.json()["expires_in"] == issued.json()["retry_after"] > 0
            assert published_codes[0].session_id == published_codes[1].session_id
            assert published_codes[0].code == published_codes[1].code
            replay = await client.post(path, json=credentials, headers=headers)
            assert replay.status_code == status.HTTP_200_OK
            assert replay.json()["session_id"] == issued.json()["session_id"]
            duplicate = await client.post(path, json=credentials)
            assert duplicate.status_code == status.HTTP_409_CONFLICT
            assert duplicate.json()["error_code"] == "otp_attempt_active"
            assert int(duplicate.headers["Retry-After"]) > 0
            assert queue.await_count == 2
            confirmation = {
                "session_id": issued.json()["session_id"],
                "otp": published_codes[0].code,
            }

            wrong_purpose = await client.post(f"{prefix}/users/register/verify", json=confirmation)
            assert wrong_purpose.status_code == status.HTTP_400_BAD_REQUEST
            confirmed = await client.post(f"{path}/verify", json=confirmation)
            assert confirmed.status_code == status.HTTP_200_OK
            assert confirmed.json()["access_token"]
            replayed = await client.post(f"{path}/verify", json=confirmation)
            assert replayed.status_code == status.HTTP_400_BAD_REQUEST
            replay_after_confirmation = await client.post(path, json=credentials, headers=headers)
            assert replay_after_confirmation.json()["session_id"] == issued.json()["session_id"]
            assert replay_after_confirmation.json()["expires_in"] == 0
            assert queue.await_count == 2
    finally:
        await container.close()
