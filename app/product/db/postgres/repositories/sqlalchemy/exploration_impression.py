from dataclasses import asdict

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.product.db.postgres.models.exploration_impression import BookExplorationImpressionModel
from app.product.dto.book.exploration_impression import BookExplorationImpressionDTO


class BookExplorationImpressionSQLAlchemyREPO:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def record(self, impressions: list[BookExplorationImpressionDTO]) -> None:
        await self._session.execute(
            insert(BookExplorationImpressionModel)
            .values([asdict(impression) for impression in impressions])
            .on_conflict_do_nothing(constraint=BookExplorationImpressionModel.__table__.primary_key)
        )
