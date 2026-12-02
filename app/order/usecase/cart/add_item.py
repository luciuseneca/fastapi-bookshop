from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.product.exceptions import BookNotFoundERR, BookUnavailableERR
from app.shared.service.infrastructure.base import is_exists
from app.order.db.sqlalchemy.repositories.cart import CartItemSQLAlchemyRepository, CartSQLAlchemyRepository
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

class AddBookToCart:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        book_repository: BookSQLAlchemyREPO,
        cart_repository: CartSQLAlchemyRepository,
        cart_item_repository: CartItemSQLAlchemyRepository,
    ):
        self._transaction = transaction
        self.book_repository = book_repository
        self.cart_repository = cart_repository
        self.cart_item_repository = cart_item_repository

    async def add(self, user_id: int, book_id: int) -> None:
        async with self._transaction:
            book = await is_exists(
                self.book_repository.get_by_id(id=book_id),
                BookNotFoundERR(),
            )

            if not book.is_available:
                raise BookUnavailableERR()

            cart_id = await self.cart_repository.get_or_create_id(user_id)
            await self.cart_item_repository.increment(cart_id, book_id)
