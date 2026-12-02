from app.order.api.requests.order.create import OrderCreateREQT, OrderItemREQT
from app.order.db.models.order import PaymentMethodENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutResultDTO
from app.order.exceptions.order import CartEmptyERR, OrderItemsLimitExceededERR
from app.order.usecase.order.purchase import BuyBooks

MAX_CART_ITEMS = 10

class BuyCart:
    """
    Покупка книг прямо из корзины пользователя.
    Берёт актуальные позиции корзины и переиспользует основной
    checkout-флоу (BuyBooks): резерв, заказ, платёж, Stripe-сессия.
    Корзина очищается позже — при подтверждении оплаты (webhook).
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
            load_order_data=lambda: self._get_order_data(user_id),
        )

    async def _get_order_data(self, user_id: int) -> OrderCreateREQT:
        cart = await self.cart_repository.get_by_customer_id(user_id=user_id)

        if cart is None or not cart.items:
            raise CartEmptyERR()

        if len(cart.items) > MAX_CART_ITEMS:
            raise OrderItemsLimitExceededERR()

        return OrderCreateREQT(
            items=[
                OrderItemREQT(book_id=item.book_id, quantity=item.quantity)
                for item in cart.items
            ]
        )
