from app.product.db.postgres.repositories.sqlalchemy.exploration_impression import (
    BookExplorationImpressionSQLAlchemyREPO,
)
from app.product.db.postgres.repositories.sqlalchemy.reco_impression import BookRecoImpressionSQLAlchemyREPO
from app.product.dto.book.exploration_impression import BookExplorationImpressionDTO
from app.product.dto.book.reco_impression import BookRecoImpressionDTO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


class BookRecoImpressionUC:
    def __init__(
        self,
        impressions: BookRecoImpressionSQLAlchemyREPO,
        exploration: BookExplorationImpressionSQLAlchemyREPO,
        transaction: SQLAlchemyTransaction,
    ):
        self._impressions = impressions
        self._exploration = exploration
        self._transaction = transaction

    async def record(self, user_id: int, tokens: list[str]) -> None:
        impressions = {}
        for token in tokens:
            item = BookRecoImpressionDTO.decode(token)
            if item is not None and item.user_id == user_id:
                impressions.setdefault((item.session_id, item.book_id), item)

        if impressions:
            async with self._transaction:
                # Единый порядок ключей для пересекающихся пакетов показов.
                recorded = await self._impressions.record([
                    impressions[key] for key in sorted(impressions)
                ])
                discoveries = [
                    BookExplorationImpressionDTO(
                        user_id=item.user_id,
                        session_id=item.session_id,
                        book_id=item.book_id,
                        variant=item.exploration_variant,
                        kind=item.exploration_kind,
                    )
                    for item in recorded if item.exploration_variant and item.exploration_kind
                ]
                if discoveries:
                    await self._exploration.record(discoveries)
