from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.user.db.postgres.models import CustomerInterestModel, UserModel, UserRoleENUM
from app.user.exception.customer.exists import CustomerNotFoundERR


class CustomerInterestsSQLAlchemyREPO:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get(self, user_id: int) -> tuple[bool, list[int]]:
        result = await self._session.execute(
            select(UserModel.interests_onboarding_pending, CustomerInterestModel.category_id)
            .outerjoin(CustomerInterestModel, CustomerInterestModel.user_id == UserModel.id)
            .where(UserModel.id == user_id, UserModel.role == UserRoleENUM.CUSTOMER)
            .order_by(CustomerInterestModel.category_id)
        )
        rows = result.all()
        if not rows:
            raise CustomerNotFoundERR()
        return rows[0][0], [category_id for _, category_id in rows if category_id is not None]

    async def lock_customer(self, user_id: int) -> UserModel:
        user = await self._session.scalar(
            select(UserModel)
            .where(UserModel.id == user_id, UserModel.role == UserRoleENUM.CUSTOMER)
            .with_for_update()
        )
        if user is None:
            raise CustomerNotFoundERR()
        return user

    async def replace(self, user_id: int, category_ids: list[int]) -> None:
        await self._session.execute(
            delete(CustomerInterestModel).where(CustomerInterestModel.user_id == user_id)
        )
        if category_ids:
            await self._session.execute(
                insert(CustomerInterestModel),
                [{"user_id": user_id, "category_id": category_id} for category_id in category_ids],
            )
