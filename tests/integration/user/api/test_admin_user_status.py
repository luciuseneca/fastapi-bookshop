import pytest
from fastapi import FastAPI, status
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqladmin import Admin

from app.admin.user.views import UserAdmin
from app.user.db.postgres.models import UserStatusENUM


@pytest.mark.asyncio
async def test_admin_can_disable_account_but_cannot_change_it_back(
    db_session, pending_customer_db,
):
    app = FastAPI()
    admin = Admin(
        app,
        session_maker=async_sessionmaker(
            bind=db_session.bind,
            join_transaction_mode="create_savepoint",
        ),
        templates_dir="app/templates",
    )
    admin.add_view(UserAdmin)
    edit_path = str(app.url_path_for(
        "admin:edit", identity=UserAdmin.identity, pk=str(pending_customer_db.id),
    ))
    form = {
        "username": pending_customer_db.username,
        "role": pending_customer_db.role.value,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        delete_path = str(app.url_path_for("admin:delete", identity=UserAdmin.identity))
        deleted = await client.delete(delete_path, params={"pks": pending_customer_db.id})
        assert deleted.status_code == status.HTTP_403_FORBIDDEN

        edit_page = await client.get(edit_path)
        assert edit_page.status_code == status.HTTP_200_OK
        assert 'selected value="pending_verification"' in edit_page.text

        disabled = await client.post(edit_path, data=dict(form, status="disabled"))
        assert disabled.status_code == status.HTTP_302_FOUND
        await db_session.refresh(pending_customer_db)
        assert pending_customer_db.status == UserStatusENUM.DISABLED

        for account_status in (UserStatusENUM.ACTIVE, UserStatusENUM.PENDING_VERIFICATION):
            rejected = await client.post(edit_path, data=dict(form, status=account_status))
            assert rejected.status_code == status.HTTP_400_BAD_REQUEST
            await db_session.refresh(pending_customer_db)
            assert pending_customer_db.status == UserStatusENUM.DISABLED
