import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.config.base import get_settings
from app.core.exception_handler import exception_handler
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.db.postgres.models import UserStatusENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.exception.customer.registration import RegistrationConfirmedSignInERR
from app.user.services.infrastructure.jwt.generator import JWTGenerator
from app.user.services.infrastructure.jwt.refresh_session import JWTRefreshAuthSession
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession
from app.user.services.usecase.customer.authorization import CustomerAuthorizationUC


@pytest.mark.asyncio
async def test_refresh_session_creation_is_attempted_after_activation_commit():
    transaction = AsyncMock()
    repository = Mock(spec=CustomerSQLAlchemyREPO)
    user = SimpleNamespace(id=1, status=UserStatusENUM.PENDING_VERIFICATION)
    repository.get_by_email.return_value = user
    otp_session = Mock(spec=OtpAuthSession)
    otp_session.get_owner.return_value = "reader@example.org"

    async def create_failed(*args, **kwargs):
        transaction.__aexit__.assert_awaited_once_with(None, None, None)
        assert user.status == UserStatusENUM.ACTIVE
        return 0

    redis = Mock(spec=RedisClient)
    redis.eval.side_effect = create_failed
    authorization = CustomerAuthorizationUC(
        transaction,
        repository,
        otp_session,
        JWTRefreshAuthSession(redis),
        Mock(spec=JWTGenerator),
        get_settings(),
    )

    with pytest.raises(RegistrationConfirmedSignInERR) as exc:
        await authorization.register_confirm(CustomerAuthConfirmREQT(session_id=uuid4(), otp="123456"))

    response = await exception_handler(Mock(), exc.value)
    assert response.status_code == 503
    assert json.loads(response.body)["error_code"] == "registration_confirmed_sign_in"
    repository.save.assert_awaited_once_with(user)
