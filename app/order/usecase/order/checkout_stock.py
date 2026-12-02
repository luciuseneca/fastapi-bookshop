from collections import Counter

from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO


async def lock_order_books(
    order: OrderModel, book_repository: BookSQLAlchemyREPO,
) -> tuple[Counter[int], dict[int, BookModel]]:
    quantities: Counter[int] = Counter()
    for item in order.items:
        quantities[item.book_id] += item.quantity

    books = await book_repository.get_list_by_ids_for_update(sorted(quantities), nowait=False)
    return quantities, {book.id: book for book in books}


async def cancel_checkout_reservation(order: OrderModel, book_repository: BookSQLAlchemyREPO) -> None:
    quantities, books = await lock_order_books(order, book_repository)
    for book_id, quantity in quantities.items():
        books[book_id].quantity += quantity

    order.status = OrderStatusENUM.CANCELED
    order.payment.status = PaymentStatusENUM.FAILED
    order.payment.stripe_checkout_request = None
    order.payment.stripe_checkout_url = None
