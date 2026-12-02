from hashlib import sha256
from typing import Optional

from sqlalchemy import BigInteger, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.shared.db.postgres.repositories.sqlalchemy.repository import BaseSQLAlchemyREPO
from app.user.db.postgres.models import OAuthProviderENUM, UserModel, UserRoleENUM, UserStatusENUM
from app.user.exception.customer.exists import CustomerAlreadyExistsERR

class CustomerSQLAlchemyREPO(BaseSQLAlchemyREPO[UserModel]):
    def __init__(self, session: AsyncSession):
        super().__init__(
            session=session,
            model=UserModel
        )

    async def save(self, new_model: UserModel) -> UserModel:
        try:
            return await super().save(new_model)
        except IntegrityError as exc:
            if getattr(exc.orig.__cause__, "constraint_name", None) == "ix_users_email_lower":
                raise CustomerAlreadyExistsERR() from None
            raise

    async def lock_registration(self, email: str) -> None:
        normalized = email.lower() if email.isascii() else await self.session.scalar(select(func.lower(email)))
        digest = sha256(f"customer-registration:{normalized}".encode()).digest()
        lock_id = int.from_bytes(digest[:8], byteorder="big", signed=True)
        await self.session.execute(select(func.pg_advisory_xact_lock(cast(lock_id, BigInteger))))

    async def lock_oauth_identity(self, provider: OAuthProviderENUM, subject: str) -> None:
        digest = sha256(f"customer-oauth:{provider.value}:{subject}".encode()).digest()
        lock_id = int.from_bytes(digest[:8], byteorder="big", signed=True)
        await self.session.execute(select(func.pg_advisory_xact_lock(cast(lock_id, BigInteger))))

    async def get_by_oauth_identity(
        self, provider: OAuthProviderENUM, subject: str,
    ) -> UserModel | None:
        stmt = (
            select(self.model)
            .where(self.model.oauth_provider == provider, self.model.oauth_id == subject)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_oauth_customer(
        self, *, email: str, username: str, provider: OAuthProviderENUM, subject: str,
    ) -> int | None:
        stmt = (
            insert(self.model)
            .values(
                email=email,
                username=username,
                role=UserRoleENUM.CUSTOMER,
                status=UserStatusENUM.ACTIVE,
                oauth_provider=provider,
                oauth_id=subject,
                interests_onboarding_pending=True,
            )
            .on_conflict_do_nothing()
            .returning(self.model.id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id_for_checkout(self, user_id: int) -> UserModel | None:
        stmt = (
            select(self.model)
            .where(self.model.id == user_id)
            # FOR NO KEY UPDATE serializes reservations and account changes
            # while allowing foreign key checks during payment confirmation.
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        return await self.session.scalar(stmt)

    async def get_by_email(
        self, email: str, *, for_update: bool = False,
    ) -> Optional[UserModel]:
        stmt = select(self.model).where(
            func.lower(self.model.email) == func.lower(email),
            self.model.role == UserRoleENUM.CUSTOMER
        )

        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_email_and_active(self, email: str) -> Optional[UserModel]:
        stmt = select(self.model).where(
            func.lower(self.model.email) == func.lower(email),
            self.model.status == UserStatusENUM.ACTIVE,
            self.model.role == UserRoleENUM.CUSTOMER
        )

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()