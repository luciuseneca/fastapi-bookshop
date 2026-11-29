from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.product.db.postgres.models.category import BookCategoryModel
from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO


class BookCategorySQLAlchemyREPO(BaseSQLAlchemyREPO[BookCategoryModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=BookCategoryModel,
        )

    async def list_titles(self) -> list[tuple[int, str]]:
        rows = await self.session.execute(
            select(self.model.id, self.model.title)
            .order_by(self.model.title, self.model.id)
        )
        return [(category_id, title) for category_id, title in rows]

    async def lock_existing_ids(self, category_ids: list[int]) -> set[int]:
        result = await self.session.scalars(
            select(self.model.id)
            .where(self.model.id.in_(category_ids))
            .order_by(self.model.id)
            .with_for_update(read=True, key_share=True)
        )
        return set(result)

    async def get_by_ids(self, category_ids: list[int]) -> list[BookCategoryModel]:
        if not category_ids:
            return []

        categories = await self.session.execute(
            select(self.model).where(
                self.model.id.in_(category_ids)
            )
        )
        return categories.scalars().all()
