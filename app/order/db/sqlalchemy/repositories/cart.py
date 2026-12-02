from sqlalchemy import Text, cast, delete, literal_column, select, tuple_
from sqlalchemy.orm import selectinload
from app.order.db.models.cart import CartItemModel, CartModel
from app.product.db.postgres.models.book import BookModel
from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO
from sqlalchemy.ext.asyncio import AsyncSession

# PostgreSQL xmin changes whenever a cart row is updated.
_CART_ITEM_VERSION = cast(literal_column("cart_items.xmin"), Text)


class CartSQLAlchemyRepository(BaseSQLAlchemyREPO[CartModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=CartModel,
        )

    async def get_by_customer_id(self, user_id: int) -> CartModel | None:
        result = await self.session.execute(
            select(self.model)
            .where(self.model.user_id == user_id)
            .options(
                selectinload(self.model.items)
                .selectinload(CartItemModel.book)
                .selectinload(BookModel.author)
            )
        )
        return result.scalar_one_or_none()

    async def get_checkout_items(self, user_id: int) -> list[tuple[int, int]]:
        result = await self.session.execute(
            select(CartItemModel.book_id, CartItemModel.quantity)
            .join(self.model, self.model.id == CartItemModel.cart_id)
            .where(self.model.user_id == user_id)
        )
        return [(book_id, quantity) for book_id, quantity in result]

    async def clear_by_customer_id(self, user_id: int) -> None:
        """Удаляет все позиции из корзины пользователя (саму корзину оставляет)."""
        cart_ids = select(CartModel.id).where(CartModel.user_id == user_id)
        await self.session.execute(
            delete(CartItemModel).where(CartItemModel.cart_id.in_(cart_ids))
        )

    async def snapshot_purchased_items(self, user_id: int, book_ids: list[int]) -> dict[str, str]:
        result = await self.session.execute(
            select(CartItemModel.id, _CART_ITEM_VERSION)
            .join(self.model, self.model.id == CartItemModel.cart_id)
            .where(self.model.user_id == user_id, CartItemModel.book_id.in_(book_ids))
        )
        return {str(item_id): version for item_id, version in result}

    async def remove_unchanged_items(self, snapshot: dict[str, str]) -> None:
        if not snapshot:
            return

        await self.session.execute(
            delete(CartItemModel)
            .where(tuple_(CartItemModel.id, _CART_ITEM_VERSION).in_(
                [(int(item_id), version) for item_id, version in snapshot.items()],
            ))
            .execution_options(synchronize_session=False)
        )


class CartItemSQLAlchemyRepository(BaseSQLAlchemyREPO[CartItemModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=CartItemModel,
        )

    async def get_by_cart_and_book_id(
        self,
        cart_id: int,
        book_id: int,
    ) -> CartItemModel | None:
        # Keep payment cleanup from removing the line between the read and edit.
        stmt = (
            select(self.model)
            .where(self.model.cart_id == cart_id, self.model.book_id == book_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return await self.session.scalar(stmt)
