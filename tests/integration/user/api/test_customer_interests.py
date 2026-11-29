import asyncio
from uuid import uuid4

import pytest
from dishka import Provider, Scope, from_context, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config.user.jwt.roles import AUTHORIZED_CUSTOMER, AUTHORIZED_MANAGER
from app.core.error_handlers import register_error_handlers
from app.product.db.postgres.models import BookCategoryModel
from app.product.db.postgres.repositories.sqlalchemy.category import BookCategorySQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api import dependencies
from app.user.api.routers.customer import customer_router
from app.user.db.postgres.models import UserModel
from app.user.db.postgres.repositories.sqlalchemy.customer_interests import (
    CustomerInterestsSQLAlchemyREPO,
)
from app.user.dto.customer.authorized import CustomerAuthorizedDTO
from app.user.services.usecase.customer.interests import CustomerInterestsUC


class CustomerInterestsTestProvider(Provider):
    session = from_context(AsyncSession, scope=Scope.APP)
    transaction = provide(SQLAlchemyTransaction, scope=Scope.REQUEST)
    interests = provide(CustomerInterestsSQLAlchemyREPO, scope=Scope.REQUEST)
    categories = provide(BookCategorySQLAlchemyREPO, scope=Scope.REQUEST)
    use_case = provide(CustomerInterestsUC, scope=Scope.REQUEST)


@pytest.fixture
def clean_redis():
    pass


@pytest.mark.asyncio
async def test_reader_can_skip_save_replace_and_clear_interests(db_session, monkeypatch):
    reader = UserModel(email="reader@example.org", username="reader", interests_onboarding_pending=True)
    other = UserModel(email="other@example.org", username="other")
    categories = [BookCategoryModel(slug=slug, title=title) for slug, title in [
        ("fiction", "Художественная литература"),
        ("science", "Наука"),
        ("art", "Искусство"),
    ]]
    db_session.add_all([reader, other, *categories])
    await db_session.flush()
    ids = [category.id for category in categories]
    roles = {
        "reader": (reader.id, AUTHORIZED_CUSTOMER),
        "other": (other.id, AUTHORIZED_CUSTOMER),
        "manager": (other.id, AUTHORIZED_MANAGER),
    }

    def decode(token):
        user_id, role = roles[token]
        return CustomerAuthorizedDTO(
            type="access_token", jti=token, exp=1, iat=0, sub=user_id, role=role,
        )

    monkeypatch.setattr(dependencies, "is_valid_jwt_access_token", decode)
    app = FastAPI()
    app.include_router(customer_router, prefix="/api")
    register_error_handlers(app)
    container = make_async_container(
        CustomerInterestsTestProvider(), context={AsyncSession: db_session}
    )
    setup_dishka(container, app)
    path = "/api/users/me/interests"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(path)
            assert response.status_code == 403
            assert (await client.get(path, headers={"Authorization": "Bearer manager"})).status_code == 403
            client.headers["Authorization"] = "Bearer reader"

            response = await client.get(path)
            assert response.status_code == 200
            assert response.json() == {
                "onboarding_pending": True,
                "category_ids": [],
                "categories": [
                    {"id": ids[2], "title": "Искусство"},
                    {"id": ids[1], "title": "Наука"},
                    {"id": ids[0], "title": "Художественная литература"},
                ],
            }
            for _ in range(2):
                assert (await client.post(f"{path}/skip")).status_code == 204
            assert (await client.get(path)).json()["onboarding_pending"] is False

            assert (await client.put(path, json={"category_ids": ids[:2]})).status_code == 204
            for invalid_ids in ([ids[0]], [ids[0], ids[0]], [ids[0], max(ids) + 1],
                                [True, ids[0]], [str(ids[0]), ids[1]], [*ids, max(ids) + 1]):
                assert (await client.put(path, json={"category_ids": invalid_ids})).status_code == 422
            assert (await client.put(
                path, json={"category_ids": ids[:2], "user_id": other.id},
            )).status_code == 422
            assert (await client.get(path)).json()["category_ids"] == ids[:2]

            assert (await client.put(path, json={"category_ids": ids[::-1]})).status_code == 204
            assert (await client.post(f"{path}/skip")).status_code == 204
            assert (await client.get(path)).json()["category_ids"] == ids
            other_state = (await client.get(path, headers={"Authorization": "Bearer other"})).json()
            assert other_state["onboarding_pending"] is False
            assert other_state["category_ids"] == []

            assert (await client.put(path, json={"category_ids": []})).status_code == 204
            assert (await client.get(path)).json()["category_ids"] == []
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_concurrent_skip_and_save_preserve_selection(engine, setup_db, monkeypatch):
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex
    user = UserModel(
        email=f"{suffix}@example.org", username=suffix, interests_onboarding_pending=True,
    )
    categories = [BookCategoryModel(slug=f"{suffix}-{index}", title=str(index)) for index in range(2)]
    async with sessions.begin() as session:
        session.add_all([user, *categories])
    ids = [category.id for category in categories]

    async with sessions() as save_session, sessions() as skip_session:
        save_repo = CustomerInterestsSQLAlchemyREPO(save_session)
        skip_repo = CustomerInterestsSQLAlchemyREPO(skip_session)
        save = CustomerInterestsUC(
            SQLAlchemyTransaction(save_session), save_repo, BookCategorySQLAlchemyREPO(save_session),
        )
        skip = CustomerInterestsUC(
            SQLAlchemyTransaction(skip_session), skip_repo, BookCategorySQLAlchemyREPO(skip_session),
        )
        skip_started = asyncio.Event()
        save_has_lock = asyncio.Event()
        replace = save_repo.replace
        lock_customer = skip_repo.lock_customer

        async def replace_when_skip_starts(user_id, category_ids):
            save_has_lock.set()
            await skip_started.wait()
            await replace(user_id, category_ids)

        async def signal_skip(user_id):
            skip_started.set()
            return await lock_customer(user_id)

        monkeypatch.setattr(save_repo, "replace", replace_when_skip_starts)
        monkeypatch.setattr(skip_repo, "lock_customer", signal_skip)

        async def skip_during_save():
            # Wait until save owns the buyer row, then start skip in another transaction.
            await save_has_lock.wait()
            await skip.skip(user.id)

        try:
            async with asyncio.timeout(5), asyncio.TaskGroup() as group:
                group.create_task(save.replace(user.id, ids))
                group.create_task(skip_during_save())
            assert await save_repo.get(user.id) == (False, ids)
        finally:
            await save_session.rollback()
            async with sessions.begin() as session:
                await session.execute(delete(UserModel).where(UserModel.id == user.id))
                await session.execute(delete(BookCategoryModel).where(BookCategoryModel.id.in_(ids)))
