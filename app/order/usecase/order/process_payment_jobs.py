from datetime import timedelta

from app.order.db.models.payment_job import PaymentJobKind
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.payment_job import PaymentJobClaim, PaymentJobSQLAlchemyRepository
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import CUSTOMER_EVENT_WEIGHTS, CustomerEventENUM, CustomerEventModel
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO


class ProcessPaymentJobs:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        payment_jobs: PaymentJobSQLAlchemyRepository,
        cart_repository: CartSQLAlchemyRepository,
        order_repository: OrderSQLAlchemyRepository,
        event_repository: CustomerEventSQLAlchemyREPO,
    ):
        self._transaction = transaction
        self._payment_jobs = payment_jobs
        self._cart_repository = cart_repository
        self._order_repository = order_repository
        self._event_repository = event_repository

    async def claim(self, lease: timedelta) -> PaymentJobClaim | None:
        async with self._transaction.root():
            return await self._payment_jobs.claim(lease)

    async def prepare(self, claim: PaymentJobClaim) -> int | None:
        async with self._transaction.root():
            job = await self._payment_jobs.get_claimed(claim)
            if job is None:
                return None

            if claim.kind == PaymentJobKind.CART:
                order = await self._order_repository.get_by_id_with_items(job.order_id, load_books=False)
                await self._cart_repository.remove_unchanged_items(
                    order.user_id,
                    [
                        (item.source_cart_item_id, item.source_cart_item_version, item.book_id, item.quantity)
                        for item in order.items
                        if item.source_cart_item_id is not None and item.source_cart_item_version is not None
                    ],
                )
                await self._payment_jobs.complete(job)
                return None

            if job.events_saved:
                order = await self._order_repository.get_by_id(job.order_id)
                return order.user_id

            order = await self._order_repository.get_by_id_with_items(job.order_id)
            self._event_repository.add_many([
                CustomerEventModel(
                    user_id=order.user_id,
                    book_id=item.book_id,
                    event_type=CustomerEventENUM.PURCHASE,
                    metada={"order_item_id": item.id},
                    category_id=item.book.category_id,
                    author_id=item.book.author_id,
                    weight=CUSTOMER_EVENT_WEIGHTS[CustomerEventENUM.PURCHASE],
                    created_at=order.payment.paid_at,
                )
                for item in order.items
            ])
            job.events_saved = True
            return order.user_id

    async def complete(self, claim: PaymentJobClaim) -> None:
        async with self._transaction.root():
            job = await self._payment_jobs.get_claimed(claim)
            if job is not None:
                await self._payment_jobs.complete(job)

    async def defer(self, claim: PaymentJobClaim, delay: timedelta) -> None:
        async with self._transaction.root():
            await self._payment_jobs.defer(claim, delay)
