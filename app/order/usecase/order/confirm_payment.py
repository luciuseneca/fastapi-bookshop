from datetime import datetime, timezone

from app.order.db.models.order import (
    OrderStatusENUM,
    PaymentStatusENUM,
)
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.db.postgres.models import (
    CUSTOMER_EVENT_WEIGHTS,
    CustomerEventENUM,
    CustomerEventModel,
)
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh


class ConfirmOrderPayment:
    """
    Подтверждает платёж и сохраняет сигналы для рекомендаций в одной транзакции.
    """

    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        order_repository: OrderSQLAlchemyRepository,
        cart_repository: CartSQLAlchemyRepository,
        event_repository: CustomerEventSQLAlchemyREPO,
        profile_refresh: CustomerRecoProfileRefresh,
    ):
        self._transaction = transaction
        self.order_repository = order_repository
        self.cart_repository = cart_repository
        self.event_repository = event_repository
        self.profile_refresh = profile_refresh

    async def confirm(
        self,
        order_id: int,
        payment_id: int,
        payment_intent_id: str | None = None,
        *,
        paid_at: datetime | None = None,
    ) -> None:
        async with self._transaction:
            # Блокировка заказа сериализует повторные и параллельные webhook.
            order = await self.order_repository.get_by_id_with_items(order_id, for_update=True)
            if order is None or order.payment is None or order.payment.id != payment_id:
                return

            payment = order.payment
            if payment.status == PaymentStatusENUM.SUCCESS:
                return

            payment.status = PaymentStatusENUM.SUCCESS
            payment.payment_intent_id = payment_intent_id
            payment.paid_at = paid_at if paid_at is not None else datetime.now(timezone.utc)
            order.status = OrderStatusENUM.PAID
            user_id = order.user_id

            self.event_repository.add_many([
                CustomerEventModel(
                    user_id=user_id,
                    book_id=item.book_id,
                    event_type=CustomerEventENUM.PURCHASE,
                    metada={"order_item_id": item.id},
                    category_id=item.book.category_id,
                    author_id=item.book.author_id,
                    weight=CUSTOMER_EVENT_WEIGHTS[CustomerEventENUM.PURCHASE],
                    created_at=payment.paid_at,
                )
                for item in order.items
            ])
            await self.cart_repository.remove_items_by_customer_and_books(
                user_id=user_id,
                book_ids=[item.book_id for item in order.items],
            )

        await self.profile_refresh.after_events_saved(user_id)
