from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction


class SQLAlchemyTransaction:
    """Own a new transaction or use a savepoint in the caller's transaction."""

    def __init__(self, session: AsyncSession):
        self._session = session
        self._transactions: list[AsyncSessionTransaction] = []

    def root(self) -> AsyncSessionTransaction:
        """Start a transaction that must commit before the next stage begins."""
        return self._session.begin()

    async def __aenter__(self):
        if self._session.in_transaction():
            transaction = self._session.begin_nested()
        else:
            transaction = self.root()

        await transaction.__aenter__()
        self._transactions.append(transaction)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        transaction = self._transactions.pop()
        return await transaction.__aexit__(exc_type, exc_val, exc_tb)

    async def commit(self):
        await self._session.commit()

    async def rollback(self):
        await self._session.rollback()
