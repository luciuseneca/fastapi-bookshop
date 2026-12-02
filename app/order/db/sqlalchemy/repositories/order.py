from datetime import datetime
from hashlib import sha256
from typing import Optional

from sqlalchemy import BigInteger, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentModel,
)
from app.order.dto.order.stripe_checkout import CheckoutReconciliationCandidate
from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO


class OrderSQLAlchemyRepository(BaseSQLAlchemyREPO[OrderModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=OrderModel,
        )

    def _detail_query(self, *, for_update: bool = False, load_books: bool = True):
        items = selectinload(self.model.items)
        if load_books:
            items = items.joinedload(OrderItemModel.book)
        stmt = select(self.model).options(items)
        if for_update:
            # Платёж читается отдельным запросом после получения блокировки заказа.
            return (
                stmt.options(selectinload(self.model.payment))
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        return stmt.options(joinedload(self.model.payment))

    async def get_by_id_with_items(
        self,
        order_id: int,
        *,
        for_update: bool = False,
        load_books: bool = True,
    ) -> Optional[OrderModel]:
        stmt = self._detail_query(for_update=for_update, load_books=load_books).where(self.model.id == order_id)
        result = await self.session.execute(stmt)
        return result.unique().scalar_one_or_none()

    async def lock_checkout_intent(self, user_id: int, idempotency_key: str) -> None:
        digest = sha256(f"order-checkout:{user_id}:{idempotency_key}".encode()).digest()
        lock_id = int.from_bytes(digest[:8], byteorder="big", signed=True)
        # Удерживаем блокировку до коммита заказа и резерва. При коллизии
        # хеша запросы подождут друг друга, но прочитают разные ключи.
        await self.session.execute(
            select(func.pg_advisory_xact_lock(literal(lock_id, type_=BigInteger)))
        )

    async def get_by_checkout_intent(self, user_id: int, idempotency_key: str) -> OrderModel | None:
        stmt = self._detail_query().where(
            self.model.user_id == user_id,
            self.model.idempotency_key == idempotency_key,
        )
        result = await self.session.execute(stmt)
        return result.unique().scalar_one_or_none()

    async def get_checkout_reconciliation_candidates(
        self,
        cutoff: datetime,
        after_id: int,
        limit: int = 100,
    ) -> list[CheckoutReconciliationCandidate]:
        stmt = (
            select(
                self.model.id,
                PaymentModel.id,
                PaymentModel.transaction_id,
                self.model.created_at,
                PaymentModel.stripe_checkout_request["expires_at"].as_integer(),
            )
            .join(PaymentModel, PaymentModel.order_id == self.model.id)
            .where(
                self.model.status == OrderStatusENUM.PENDING,
                self.model.created_at < cutoff,
                self.model.id > after_id,
            )
            .order_by(self.model.id)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [CheckoutReconciliationCandidate(*row) for row in result]

    async def get_by_id_for_customer(
        self,
        order_id: int,
        user_id: int,
    ) -> Optional[OrderModel]:
        stmt = self._detail_query().where(
            self.model.id == order_id,
            self.model.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.unique().scalar_one_or_none()

    async def get_last_for_customer(
        self,
        user_id: int,
    ) -> Optional[OrderModel]:
        stmt = (
            self._detail_query()
            .where(self.model.user_id == user_id)
            .order_by(self.model.id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.unique().scalar_one_or_none()

    async def get_list_for_customer(
        self,
        user_id: int,
        status: Optional[OrderStatusENUM] = None,
        limit: int = 10,
    ) -> list[OrderModel]:
        stmt = (
            self._detail_query()
            .where(self.model.user_id == user_id)
            .order_by(self.model.id.desc())
            .limit(limit)
        )

        if status is not None:
            stmt = stmt.where(self.model.status == status)

        result = await self.session.execute(stmt)
        return list(result.unique().scalars().all())


class OrderItemSQLAlchemyRepository(BaseSQLAlchemyREPO[OrderItemModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=OrderItemModel,
        )

    async def get_list_by_order_id(self, order_id: int) -> list[OrderItemModel]:
        stmt = select(self.model).where(self.model.order_id == order_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class PaymentSQLAlchemyRepository(BaseSQLAlchemyREPO[PaymentModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=PaymentModel,
        )

    async def get_by_order_id(self, order_id: int) -> Optional[PaymentModel]:
        stmt = select(self.model).where(self.model.order_id == order_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
