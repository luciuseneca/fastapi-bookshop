from uuid import UUID

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.order.db.models.cart import CartItemModel, CartModel
from app.order.dto.order.checkout import CheckoutItemDTO
from app.product.db.postgres.models.book import BookModel
from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO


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
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_or_create_id(self, user_id: int) -> int:
        stmt = insert(self.model).values(user_id=user_id)
        stmt = stmt.on_conflict_do_update(
            index_elements=[self.model.user_id],
            set_={self.model.user_id: stmt.excluded.user_id},
        ).returning(self.model.id)
        return (await self.session.execute(stmt)).scalar_one()

    async def get_checkout_items(self, user_id: int) -> list[CheckoutItemDTO]:
        result = await self.session.execute(
            select(CartItemModel.book_id, CartItemModel.quantity, CartItemModel.id, CartItemModel.version)
            .join(self.model, self.model.id == CartItemModel.cart_id)
            .where(self.model.user_id == user_id)
        )
        return [
            CheckoutItemDTO(
                book_id=book_id,
                quantity=quantity,
                source_cart_item_id=item_id,
                source_cart_item_version=version,
            )
            for book_id, quantity, item_id, version in result
        ]

    async def clear_by_customer_id(self, user_id: int) -> None:
        """Удаляет все позиции из корзины пользователя (саму корзину оставляет)."""
        cart_ids = select(CartModel.id).where(CartModel.user_id == user_id)
        await self.session.execute(
            delete(CartItemModel).where(CartItemModel.cart_id.in_(cart_ids))
        )

    async def remove_unchanged_items(
        self, user_id: int, snapshot: list[tuple[int, UUID, int, int]],
    ) -> None:
        if not snapshot:
            return

        # Keep the owner stable while deleting the matching lines.
        cart_id = (
            select(self.model.id)
            .where(self.model.user_id == user_id)
            .with_for_update(read=True)
            .scalar_subquery()
        )
        await self.session.execute(
            delete(CartItemModel)
            .where(
                CartItemModel.cart_id == cart_id,
                tuple_(
                    CartItemModel.id, CartItemModel.version, CartItemModel.book_id, CartItemModel.quantity,
                ).in_(snapshot),
            )
            .execution_options(synchronize_session=False)
        )


class CartItemSQLAlchemyRepository(BaseSQLAlchemyREPO[CartItemModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=CartItemModel,
        )

    async def increment(self, cart_id: int, book_id: int) -> None:
        await self.session.execute(
            insert(self.model)
            .values(cart_id=cart_id, book_id=book_id, quantity=1)
            .on_conflict_do_update(
                index_elements=[self.model.cart_id, self.model.book_id],
                set_={
                    self.model.quantity: self.model.quantity + 1,
                    self.model.version: func.gen_random_uuid(),
                },
            )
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
