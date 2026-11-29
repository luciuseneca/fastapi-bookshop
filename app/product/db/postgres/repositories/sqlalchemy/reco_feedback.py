from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.models.reco_feedback import BookRecommendationDismissalModel
from app.product.dto.book.reco_feedback import BookRecoFeedbackDTO, HiddenBooksPageDTO


def book_is_visible_in_recommendations(user_id: int):
    return ~select(BookRecommendationDismissalModel.id).where(
        BookRecommendationDismissalModel.user_id == user_id,
        BookRecommendationDismissalModel.book_id == BookModel.id,
    ).exists()


class BookRecoFeedbackSQLAlchemyREPO:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def for_customer(self, user_id: int) -> BookRecoFeedbackDTO:
        rows = (await self._session.execute(
            select(BookModel.id, BookModel.author_id, BookModel.category_id)
            .join(BookRecommendationDismissalModel)
            .where(BookRecommendationDismissalModel.user_id == user_id)
        )).all()
        return BookRecoFeedbackDTO(
            hidden_ids=frozenset(row.id for row in rows),
            author_ids=frozenset(row.author_id for row in rows),
            category_ids=frozenset(row.category_id for row in rows),
        )

    async def list_hidden(
        self, user_id: int, before_id: int | None, limit: int,
    ) -> HiddenBooksPageDTO:
        dismissal = BookRecommendationDismissalModel
        stmt = (
            select(dismissal.id, BookModel)
            .join(BookModel)
            .where(dismissal.user_id == user_id)
            .options(selectinload(BookModel.author), selectinload(BookModel.category))
            .order_by(dismissal.id.desc())
            .limit(limit + 1)
        )
        if before_id is not None:
            stmt = stmt.where(dismissal.id < before_id)
        rows = (await self._session.execute(stmt)).all()
        return HiddenBooksPageDTO(
            books=[book for _, book in rows[:limit]],
            next=rows[limit - 1][0] if len(rows) > limit else None,
        )

    async def hide(self, user_id: int, book_id: int) -> bool:
        existing_book = await self._session.scalar(
            select(BookModel.id)
            .where(BookModel.id == book_id)
            .with_for_update(read=True, key_share=True)
        )
        if existing_book is None:
            return False

        dismissal = BookRecommendationDismissalModel
        await self._session.execute(
            insert(dismissal)
            .values(user_id=user_id, book_id=book_id)
            .on_conflict_do_nothing(index_elements=[dismissal.user_id, dismissal.book_id])
        )
        return True

    async def restore(self, user_id: int, book_id: int) -> None:
        await self._session.execute(
            delete(BookRecommendationDismissalModel).where(
                BookRecommendationDismissalModel.user_id == user_id,
                BookRecommendationDismissalModel.book_id == book_id,
            )
        )
