from datetime import datetime, timedelta
from hashlib import sha256
from typing import Optional

from sqlalchemy import BigInteger, and_, false, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentModel,
    PaymentStatusENUM,
    StripeWebhookEventModel,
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

    async def claim_stripe_event(
        self, event_id: str, event_type: str, session_id: str | None,
    ) -> StripeWebhookEventModel | None:
        stmt = (
            insert(StripeWebhookEventModel)
            .values(event_id=event_id, event_type=event_type, session_id=session_id)
            .on_conflict_do_nothing(index_elements=[StripeWebhookEventModel.event_id])
            .returning(StripeWebhookEventModel)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_stripe_binding_conflict(
        self, payment_id: int, session_id: str, payment_intent_id: str | None,
    ) -> str | None:
        stmt = select(PaymentModel.transaction_id).where(
            PaymentModel.id != payment_id,
            or_(
                PaymentModel.transaction_id == session_id,
                PaymentModel.payment_intent_id == payment_intent_id if payment_intent_id is not None else false(),
            ),
        ).limit(1)
        match = (await self.session.execute(stmt)).first()
        if match is None:
            return None
        return "session_already_linked" if match.transaction_id == session_id else "payment_intent_already_linked"

    async def get_checkout_retry_ids(self, now: datetime, after_id: int, limit: int = 100) -> list[int]:
        cutoff = now - timedelta(seconds=10)
        started = PaymentModel.stripe_checkout_started_at
        expires_at = PaymentModel.stripe_checkout_request["expires_at"].as_integer()
        stmt = (
            select(self.model.id)
            .join(PaymentModel, PaymentModel.order_id == self.model.id)
            .where(
                self.model.status == OrderStatusENUM.PENDING,
                self.model.created_at < cutoff,
                self.model.id > after_id,
                PaymentModel.status == PaymentStatusENUM.PENDING,
                PaymentModel.transaction_id.is_(None),
                PaymentModel.stripe_checkout_request.is_not(None),
                or_(
                    PaymentModel.stripe_checkout_rejected_at.is_not(None),
                    and_(started.is_(None), PaymentModel.stripe_checkout_attempt_id.is_not(None)),
                    and_(or_(started.is_(None), started < cutoff), expires_at > int(now.timestamp())),
                ),
            )
            .order_by(self.model.id)
            .limit(limit)
        )
        return list((await self.session.scalars(stmt)).all())

    async def get_checkout_reconciliation_candidates(
        self,
        cutoff: datetime,
        after_id: int,
        limit: int = 100,
        *,
        unresolved_cutoff: datetime | None = None,
    ) -> list[CheckoutReconciliationCandidate]:
        stmt = (
            select(
                self.model.id,
                PaymentModel.id,
                PaymentModel.transaction_id,
                self.model.created_at,
                PaymentModel.stripe_checkout_request["expires_at"].as_integer(),
                PaymentModel.stripe_checkout_attempt_id,
            )
            .join(PaymentModel, PaymentModel.order_id == self.model.id)
            .where(
                self.model.status == OrderStatusENUM.PENDING,
                or_(
                    self.model.created_at < cutoff,
                    and_(PaymentModel.transaction_id.is_(None), self.model.created_at < (unresolved_cutoff or cutoff)),
                ),
                self.model.id > after_id,
                PaymentModel.stripe_checkout_rejected_at.is_(None),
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
