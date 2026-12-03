from datetime import datetime, timedelta
from hashlib import sha256
from typing import Optional
from uuid import UUID

from sqlalchemy import BigInteger, and_, case, false, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.order.db.models.fulfillment import OrderFulfillmentTransitionModel
from app.order.db.models.order import (
    OrderItemModel,
    OrderModel,
    OrderStatusENUM,
    PaymentModel,
    PaymentStatusENUM,
    StripePaymentReviewModel,
    StripeWebhookEventModel,
)
from app.order.dto.order.stripe_checkout import CheckoutReconciliationCandidate
from app.order.dto.order.stripe_post_payment import StripePaymentReview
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

    async def get_pending_reservation_usage(self, user_id: int) -> tuple[int, int]:
        stmt = (
            select(
                func.count(self.model.id.distinct()),
                func.coalesce(func.sum(OrderItemModel.quantity), 0),
            )
            .select_from(self.model)
            .outerjoin(OrderItemModel, OrderItemModel.order_id == self.model.id)
            .where(self.model.user_id == user_id, self.model.status == OrderStatusENUM.PENDING)
        )
        order_count, unit_count = (await self.session.execute(stmt)).one()
        return order_count, unit_count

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

    async def record_stripe_payment_review(
        self, event_id: str, event_type: str, review: StripePaymentReview,
    ) -> tuple[int | None, int | None]:
        self.session.add(StripePaymentReviewModel(
            event_id=event_id,
            event_type=event_type,
            object_id=review.object_id,
            payment_intent_id=review.payment_intent_id,
            charge_id=review.charge_id,
            provider_status=review.status,
            amount_minor=review.amount_minor,
            currency=review.currency,
            event_at=review.event_at,
        ))
        if review.payment_intent_id is not None:
            stmt = select(PaymentModel.order_id, PaymentModel.id).where(
                PaymentModel.payment_intent_id == review.payment_intent_id,
            )
            match = (await self.session.execute(stmt)).one_or_none()
            if match is not None:
                return match.order_id, match.id
        return None, None

    def add_fulfillment_transition(self, transition: OrderFulfillmentTransitionModel) -> None:
        self.session.add(transition)

    async def list_fulfillment_transitions(self, order_id: int) -> list[OrderFulfillmentTransitionModel]:
        stmt = (
            select(OrderFulfillmentTransitionModel)
            .where(OrderFulfillmentTransitionModel.order_id == order_id)
            .order_by(OrderFulfillmentTransitionModel.created_at, OrderFulfillmentTransitionModel.from_status)
        )
        return list((await self.session.scalars(stmt)).all())

    async def lock_stripe_payment_review(self, event_id: str) -> StripePaymentReviewModel | None:
        return await self.session.get(
            StripePaymentReviewModel, event_id, with_for_update=True, populate_existing=True,
        )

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

    def _checkout_reconciliation_due(self, now):
        # Older linked sessions have no saved deadline. Poll Stripe after a fixed
        # grace period so changing the Checkout TTL doesn't reinterpret them.
        return and_(
            self.model.status == OrderStatusENUM.PENDING,
            PaymentModel.status == PaymentStatusENUM.PENDING,
            PaymentModel.stripe_checkout_rejected_at.is_(None),
            or_(
                and_(
                    PaymentModel.transaction_id.is_(None),
                    self.model.created_at <= now - timedelta(minutes=2),
                ),
                and_(
                    PaymentModel.transaction_id.is_not(None),
                    func.coalesce(
                        PaymentModel.stripe_checkout_expires_at,
                        self.model.created_at + timedelta(minutes=45),
                    ) <= now,
                ),
            ),
        )

    async def oldest_unreconciled_checkout_age(self) -> float:
        now = func.now()
        stmt = (
            select(func.extract("epoch", now - func.min(PaymentModel.created_at)))
            .select_from(self.model)
            .join(PaymentModel, PaymentModel.order_id == self.model.id)
            .where(self._checkout_reconciliation_due(now))
        )
        return max(0.0, float(await self.session.scalar(stmt) or 0))

    async def claim_checkout_reconciliation_batch(
        self, *, token: UUID, lease: timedelta, limit: int,
    ) -> list[CheckoutReconciliationCandidate]:
        now = func.now()
        available = and_(
            or_(
                PaymentModel.stripe_reconciliation_next_at.is_(None),
                PaymentModel.stripe_reconciliation_next_at <= now,
            ),
            or_(
                PaymentModel.stripe_reconciliation_lease_until.is_(None),
                PaymentModel.stripe_reconciliation_lease_until <= now,
            ),
        )
        stmt = (
            select(
                self.model.id,
                PaymentModel.id,
                PaymentModel.transaction_id,
                self.model.created_at,
                PaymentModel.stripe_checkout_request["expires_at"].as_integer(),
                PaymentModel.stripe_checkout_attempt_id,
                PaymentModel.stripe_reconciliation_attempts,
            )
            .join(PaymentModel, PaymentModel.order_id == self.model.id)
            .where(self._checkout_reconciliation_due(now), available)
            .order_by(self.model.created_at, self.model.id)
            .limit(limit)
            # Use the same lock order as Checkout creation and webhook handling.
            .with_for_update(of=self.model, skip_locked=True)
        )
        result = await self.session.execute(stmt)
        candidates = [CheckoutReconciliationCandidate(*row) for row in result]
        if not candidates:
            return []
        # A concurrent claim or finish can change a payment after SELECT's
        # snapshot was taken. Recheck availability in the UPDATE and honor RETURNING.
        claimed = await self.session.scalars(
            update(PaymentModel)
            .where(PaymentModel.id.in_([candidate.payment_id for candidate in candidates]), available)
            .values(
                stripe_reconciliation_token=token,
                stripe_reconciliation_lease_until=func.clock_timestamp() + lease,
            )
            .returning(PaymentModel.id)
            .execution_options(synchronize_session=False)
        )
        claimed_ids = set(claimed)
        return [candidate for candidate in candidates if candidate.payment_id in claimed_ids]

    @staticmethod
    def _active_checkout_reconciliation_claim(payment_id: int, token: UUID):
        return and_(
            PaymentModel.id == payment_id,
            PaymentModel.stripe_reconciliation_token == token,
            PaymentModel.stripe_reconciliation_lease_until > func.clock_timestamp(),
        )

    async def checkout_reconciliation_claim_active(self, payment_id: int, token: UUID) -> bool:
        stmt = select(PaymentModel.id).where(self._active_checkout_reconciliation_claim(payment_id, token))
        return await self.session.scalar(stmt) is not None

    async def finish_checkout_reconciliation(
        self, *, payment_id: int, token: UUID, attempts: int, retry_after: timedelta | None,
    ) -> bool:
        pending = (
            select(self.model.id)
            .where(self.model.id == PaymentModel.order_id, self.model.status == OrderStatusENUM.PENDING)
            .exists()
        )
        stmt = (
            update(PaymentModel)
            .where(self._active_checkout_reconciliation_claim(payment_id, token))
            .values(
                stripe_reconciliation_token=None,
                stripe_reconciliation_lease_until=None,
                stripe_reconciliation_attempts=case((pending, attempts), else_=0),
                stripe_reconciliation_next_at=(
                    case((pending, func.clock_timestamp() + retry_after)) if retry_after is not None else None
                ),
            )
            .returning(PaymentModel.stripe_reconciliation_next_at)
            .execution_options(synchronize_session=False)
        )
        return await self.session.scalar(stmt) is not None

    async def get_by_id_for_customer(
        self,
        order_id: int,
        user_id: int,
        *,
        load_items: bool = True,
    ) -> Optional[OrderModel]:
        query = self._detail_query() if load_items else (
            select(self.model)
            .options(joinedload(self.model.payment))
            .execution_options(populate_existing=True)
        )
        stmt = query.where(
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

    async def get_customer_order_options(
        self,
        *,
        user_id: int,
        before_id: int | None,
        limit: int,
    ) -> list[tuple[int, datetime]]:
        stmt = (
            select(self.model.id, self.model.created_at)
            .where(self.model.user_id == user_id)
            .order_by(self.model.id.desc())
            .limit(limit)
        )
        if before_id is not None:
            stmt = stmt.where(self.model.id < before_id)

        return [(order_id, created_at) for order_id, created_at in (await self.session.execute(stmt)).all()]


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
