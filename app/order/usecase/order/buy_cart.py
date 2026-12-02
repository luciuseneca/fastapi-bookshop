from app.order.db.models.order import PaymentMethodENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutItemDTO, CheckoutResultDTO
from app.order.exceptions.order import CartEmptyERR, OrderItemsLimitExceededERR
from app.order.usecase.order.purchase import BuyBooks

MAX_CART_ITEMS = 10

class BuyCart:
    """
    Покупка книг прямо из корзины пользователя.
    Берёт актуальные позиции корзины и переиспользует основной
    checkout-флоу (BuyBooks): резерв, заказ, платёж, Stripe-сессия.
    После оплаты фоновая задача убирает только неизменившиеся позиции.
    """

    def __init__(
        self,
        cart_repository: CartSQLAlchemyRepository,
        buy_books: BuyBooks,
    ):
        self.cart_repository = cart_repository
        self.buy_books = buy_books

    async def buy(
        self,
        user_id: int,
        payment_method: PaymentMethodENUM = PaymentMethodENUM.CARD,
        *,
        idempotency_key: str,
    ) -> CheckoutResultDTO:
        return await self.buy_books.buy(
            user_id=user_id,
            payment_method=payment_method,
            idempotency_key=idempotency_key,
            load_cart_items=lambda: self._get_checkout_items(user_id),
        )

    async def _get_checkout_items(self, user_id: int) -> list[CheckoutItemDTO]:
        items = await self.cart_repository.get_checkout_items(user_id=user_id)

        if not items:
            raise CartEmptyERR()

        if len(items) > MAX_CART_ITEMS:
            raise OrderItemsLimitExceededERR()

        return items
