import pytest
from unittest.mock import (
    AsyncMock,
    MagicMock,
    Mock,
)
from app.core.config.user.test.dto import user_test_conf
from app.user.services.infrastructure.otp.auth_session import OtpAuthSession
from app.user.db.postgres.models import UserRoleENUM
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO

@pytest.fixture
def fake_customer_repository() -> CustomerSQLAlchemyREPO:
    fake = Mock(spec=CustomerSQLAlchemyREPO)

    fake.get_by_email_and_active = AsyncMock()
    fake.get_by_email = AsyncMock()
    fake.get_by_email_and_inactive = AsyncMock()

    return fake


@pytest.fixture
def fake_otp_repository() -> OtpAuthSession:
    fake = Mock(spec=OtpAuthSession)

    fake.create = AsyncMock()

    return fake


@pytest.fixture
def fake_customer():
    user = MagicMock()
    user.email = user_test_conf.email
    user.password = user_test_conf.password
    user.is_active = user_test_conf.is_active
    user.role = UserRoleENUM.CUSTOMER
    user.oauth_provider = None

    return user
