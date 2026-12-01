from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.models.reco_impression import BookRecoImpressionModel
from app.product.dto.book.reco_impression import BookRecoImpressionDTO


_RECENT_IMPRESSIONS_WINDOW = timedelta(days=3)
_RECENT_IMPRESSIONS_LIMIT = 300


class BookRecoImpressionSQLAlchemyREPO:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get_recent_book_ids(self, user_id: int) -> set[int]:
        impression = BookRecoImpressionModel
        since = datetime.now(timezone.utc) - _RECENT_IMPRESSIONS_WINDOW
        result = await self._session.scalars(
            select(impression.book_id)
            .where(impression.user_id == user_id, impression.shown_at >= since)
            .order_by(impression.shown_at.desc())
            .limit(_RECENT_IMPRESSIONS_LIMIT)
        )
        return set(result)

    async def record(self, impressions: list[BookRecoImpressionDTO]) -> list[BookRecoImpressionDTO]:
        # Карточка могла остаться в браузере после удаления книги из каталога.
        book_ids = {item.book_id for item in impressions}
        existing_ids = set(await self._session.scalars(
            select(BookModel.id)
            .where(BookModel.id.in_(book_ids))
            .with_for_update(read=True, key_share=True)
        ))
        impressions = [item for item in impressions if item.book_id in existing_ids]
        if not impressions:
            return []

        model = BookRecoImpressionModel
        result = await self._session.execute(
            insert(model)
            .values([
                {
                    "user_id": item.user_id,
                    "session_id": item.session_id,
                    "book_id": item.book_id,
                    "page": item.page,
                    "position": item.position,
                    "source": item.source,
                }
                for item in impressions
            ])
            .on_conflict_do_nothing(constraint=model.__table__.primary_key)
            .returning(model.session_id, model.book_id)
        )
        inserted_keys = set(result.tuples())
        return [item for item in impressions if (item.session_id, item.book_id) in inserted_keys]
