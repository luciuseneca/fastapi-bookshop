from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.support.dto.customer_chat import SupportOrderOption, SupportOrderPage


class CustomerOrdersForSupportQH:
    PAGE_SIZE = 20

    def __init__(self, order_repository: OrderSQLAlchemyRepository):
        self._orders = order_repository

    async def execute(self, user_id: int, before_id: int | None) -> SupportOrderPage:
        rows = await self._orders.get_customer_order_options(
            user_id=user_id,
            before_id=before_id,
            limit=self.PAGE_SIZE + 1,
        )
        orders = [
            SupportOrderOption(id=order_id, created_at=created_at)
            for order_id, created_at in rows[:self.PAGE_SIZE]
        ]
        return SupportOrderPage(
            orders=orders,
            next_before_id=orders[-1].id if len(rows) > self.PAGE_SIZE else None,
        )
