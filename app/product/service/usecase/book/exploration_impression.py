from app.product.db.postgres.repositories.sqlalchemy.exploration_impression import (
    BookExplorationImpressionSQLAlchemyREPO,
)
from app.product.dto.book.exploration_impression import BookExplorationImpressionDTO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


class BookExplorationImpressionUC:
    def __init__(
        self,
        impressions: BookExplorationImpressionSQLAlchemyREPO,
        transaction: SQLAlchemyTransaction,
    ):
        self._impressions = impressions
        self._transaction = transaction

    async def record(self, user_id: int, tokens: list[str]) -> None:
        impressions = []
        for token in tokens:
            impression = BookExplorationImpressionDTO.decode(token)
            if impression is not None and impression.user_id == user_id:
                impressions.append(impression)

        if impressions:
            async with self._transaction:
                await self._impressions.record(impressions)
