import pytest
from faker import Faker


def pytest_addoption(parser):
    parser.addoption(
        "--alembic-schema",
        action="store_true",
        help="Run integration tests against Alembic head in an isolated PostgreSQL schema",
    )


@pytest.fixture
def faker_() -> Faker:
    return Faker()
