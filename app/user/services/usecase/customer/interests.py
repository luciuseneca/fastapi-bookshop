from app.product.db.postgres.repositories.sqlalchemy.category import BookCategorySQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.exception import AppException
from app.user.db.postgres.repositories.sqlalchemy.customer_interests import (
    CustomerInterestsSQLAlchemyREPO,
)
from app.user.dto.customer.interests import CustomerInterestCategoryDTO, CustomerInterestsDTO


class UnknownInterestCategoryERR(AppException):
    msg = "Один или несколько разделов больше недоступны. Обновите страницу."
    code = 422


class CustomerInterestsUC:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        interests: CustomerInterestsSQLAlchemyREPO,
        categories: BookCategorySQLAlchemyREPO,
    ):
        self._transaction = transaction
        self._interests = interests
        self._categories = categories

    async def get(self, user_id: int) -> CustomerInterestsDTO:
        categories = await self._categories.list_titles()
        pending, category_ids = await self._interests.get(user_id)
        return CustomerInterestsDTO(
            category_ids=category_ids,
            categories=[CustomerInterestCategoryDTO(id=cat_id, title=title) for cat_id, title in categories],
            onboarding_pending=pending,
        )

    async def replace(self, user_id: int, category_ids: list[int]) -> None:
        async with self._transaction:
            user = await self._interests.lock_customer(user_id)
            if category_ids and await self._categories.lock_existing_ids(category_ids) != set(category_ids):
                raise UnknownInterestCategoryERR()

            await self._interests.replace(user_id, category_ids)
            user.interests_onboarding_pending = False

    async def skip(self, user_id: int) -> None:
        async with self._transaction:
            user = await self._interests.lock_customer(user_id)
            user.interests_onboarding_pending = False
