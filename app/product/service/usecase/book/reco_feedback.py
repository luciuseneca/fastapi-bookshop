from app.product.db.postgres.repositories.sqlalchemy.reco_feedback import BookRecoFeedbackSQLAlchemyREPO
from app.product.dto.book.reco_feedback import HiddenBooksPageDTO
from app.product.exceptions.book.exists import BookNotFoundERR
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction


class BookRecoFeedbackUC:
    def __init__(self, feedback: BookRecoFeedbackSQLAlchemyREPO, transaction: SQLAlchemyTransaction):
        self._feedback = feedback
        self._transaction = transaction

    async def list_hidden(self, user_id: int, before_id: int | None) -> HiddenBooksPageDTO:
        return await self._feedback.list_hidden(user_id, before_id, limit=20)

    async def hide(self, user_id: int, book_id: int) -> None:
        async with self._transaction:
            if not await self._feedback.hide(user_id, book_id):
                raise BookNotFoundERR()

    async def restore(self, user_id: int, book_id: int) -> None:
        async with self._transaction:
            await self._feedback.restore(user_id, book_id)
