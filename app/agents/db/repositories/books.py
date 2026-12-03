from collections.abc import Collection
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.product.db.postgres.models.author import AuthorModel
from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.models.category import BookCategoryModel
from app.shared.pricing import PRICE_PRECISION, discounted_amount


class AgentBooksSQLAlchemyREPO:
    """Read-only book queries used by the AI agent (exact filters branch)."""

    def __init__(self, session: AsyncSession):
        self._session = session

    def _base_query(self):
        return (
            select(BookModel)
            .options(
                joinedload(BookModel.author),
                joinedload(BookModel.category),
            )
            .where(BookModel.is_available.is_(True), BookModel.quantity > 0)
            .execution_options(populate_existing=True)
        )

    async def get_by_ids(self, book_ids: list[int]) -> list[BookModel]:
        if not book_ids:
            return []

        stmt = self._base_query().where(BookModel.id.in_(book_ids))
        result = await self._session.execute(stmt)
        books = result.scalars().all()

        # keep the ranking produced by vector search
        order = {book_id: idx for idx, book_id in enumerate(book_ids)}
        return sorted(books, key=lambda b: order.get(b.id, len(order)))

    async def search_by_filters(
        self,
        title: Optional[str] = None,
        author_name: Optional[str] = None,
        category_name: Optional[str] = None,
        price_min: Optional[Decimal] = None,
        price_max: Optional[Decimal] = None,
        rating_min: Optional[Decimal] = None,
        limit: int = 10,
        *,
        candidate_ids: list[int] | None = None,
        exclude_ids: Collection[int] = (),
        exclude_keys: Collection[str] = (),
        exclude_author_ids: Collection[int] = (),
    ) -> list[BookModel]:
        if candidate_ids == []:
            return []

        stmt = self._base_query()

        if title:
            stmt = stmt.where(BookModel.title.ilike(f"%{title}%"))

        if author_name or exclude_keys:
            stmt = stmt.join(
                AuthorModel,
                BookModel.author_id == AuthorModel.id,
            )
        if author_name:
            stmt = stmt.where(AuthorModel.name.ilike(f"%{author_name}%"))
        if exclude_keys:
            identity = func.concat(
                func.lower(func.trim(BookModel.title)),
                "|",
                func.lower(func.trim(AuthorModel.name)),
            )
            stmt = stmt.where(identity.not_in(exclude_keys))
        if exclude_ids:
            stmt = stmt.where(BookModel.id.not_in(exclude_ids))
        if exclude_author_ids:
            stmt = stmt.where(BookModel.author_id.not_in(exclude_author_ids))

        if category_name:
            stmt = stmt.join(
                BookCategoryModel,
                BookModel.category_id == BookCategoryModel.id,
            ).where(
                BookCategoryModel.title.ilike(f"%{category_name}%")
                | BookCategoryModel.slug.ilike(f"%{category_name}%")
            )

        price = func.round(
            discounted_amount(BookModel.price, BookModel.discount_percent),
            PRICE_PRECISION,
        )
        if price_min is not None:
            stmt = stmt.where(price >= price_min)

        if price_max is not None:
            stmt = stmt.where(price <= price_max)

        if rating_min is not None:
            stmt = stmt.where(BookModel.rating >= rating_min)

        if candidate_ids is None:
            stmt = stmt.order_by(
                BookModel.rating.desc(),
                BookModel.total_sales.desc(),
                BookModel.id,
            ).limit(limit)
        else:
            stmt = stmt.where(BookModel.id.in_(candidate_ids))

        result = await self._session.execute(stmt)
        books = list(result.scalars().all())
        if candidate_ids is None:
            return books

        by_id = {book.id: book for book in books}
        return [by_id[book_id] for book_id in candidate_ids if book_id in by_id][:limit]
