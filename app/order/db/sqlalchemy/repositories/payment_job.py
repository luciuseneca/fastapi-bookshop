from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.order.db.models.payment_job import PaymentJobKind, PaymentJobModel


@dataclass(frozen=True, slots=True)
class PaymentJobClaim:
    order_id: int
    kind: PaymentJobKind
    token: UUID
    attempts: int


class PaymentJobSQLAlchemyRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def enqueue(self, order_id: int, cart_snapshot: dict[str, str]) -> None:
        self._session.add(PaymentJobModel(order_id=order_id, kind=PaymentJobKind.RECOMMENDATIONS))
        if cart_snapshot:
            self._session.add(PaymentJobModel(
                order_id=order_id,
                kind=PaymentJobKind.CART,
                cart_snapshot=cart_snapshot,
            ))

    async def claim(self, lease: timedelta) -> PaymentJobClaim | None:
        job = await self._session.scalar(
            select(PaymentJobModel)
            .where(PaymentJobModel.available_at <= func.statement_timestamp())
            .order_by(PaymentJobModel.available_at, PaymentJobModel.order_id, PaymentJobModel.kind)
            .limit(1)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if job is None:
            return None

        token = uuid4()
        job.lease_token = token
        job.available_at = func.clock_timestamp() + lease
        job.attempts = min(job.attempts + 1, 16)
        return PaymentJobClaim(job.order_id, PaymentJobKind(job.kind), token, job.attempts)

    async def get_claimed(self, claim: PaymentJobClaim) -> PaymentJobModel | None:
        return await self._session.scalar(select(PaymentJobModel).where(
            PaymentJobModel.order_id == claim.order_id,
            PaymentJobModel.kind == claim.kind,
            PaymentJobModel.lease_token == claim.token,
            PaymentJobModel.available_at > func.clock_timestamp(),
        ).with_for_update())

    async def complete(self, job: PaymentJobModel) -> None:
        await self._session.delete(job)

    async def defer(self, claim: PaymentJobClaim, delay: timedelta) -> None:
        job = await self.get_claimed(claim)
        if job is not None:
            job.lease_token = None
            job.available_at = func.clock_timestamp() + delay
