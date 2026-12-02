import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


@pytest_asyncio.fixture
async def engine():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE changes (id INTEGER PRIMARY KEY)"))
        yield engine
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [True, False])
async def test_savepoint_does_not_commit_caller_transaction(engine, explicit):
    async with AsyncSession(engine) as session:
        if explicit:
            await session.begin()
        await session.execute(text("INSERT INTO changes (id) VALUES (1)"))
        async with SQLAlchemyTransaction(session):
            await session.execute(text("INSERT INTO changes (id) VALUES (2)"))

        assert session.in_transaction()
        assert not session.in_nested_transaction()
        await session.rollback()

    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT COUNT(*) FROM changes")) == 0


@pytest.mark.asyncio
async def test_root_requires_and_commits_its_own_transaction(engine):
    async with AsyncSession(engine) as session:
        transaction = SQLAlchemyTransaction(session)
        async with session.begin():
            with pytest.raises(InvalidRequestError):
                async with transaction.root():
                    pytest.fail("a root operation must start a new transaction")
            assert session.in_transaction()

        async with transaction.root():
            await session.execute(text("INSERT INTO changes (id) VALUES (1)"))
        assert not session.in_transaction()

    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT COUNT(*) FROM changes")) == 1


@pytest.mark.asyncio
async def test_nested_failure_rolls_back_only_the_savepoint(engine):
    async with AsyncSession(engine) as session:
        transaction = SQLAlchemyTransaction(session)
        async with transaction:
            await session.execute(text("INSERT INTO changes (id) VALUES (1)"))
            with pytest.raises(ValueError, match="rollback savepoint"):
                async with transaction:
                    await session.execute(text("INSERT INTO changes (id) VALUES (2)"))
                    raise ValueError("rollback savepoint")
            await session.execute(text("INSERT INTO changes (id) VALUES (3)"))
        assert not session.in_transaction()

    async with engine.connect() as conn:
        assert (await conn.scalars(text("SELECT id FROM changes ORDER BY id"))).all() == [1, 3]
