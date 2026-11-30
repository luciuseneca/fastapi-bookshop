from __future__ import annotations
from datetime import datetime, timezone
from app.user.db.postgres.models import UserModel, UserStatusENUM
from app.user.exception.customer.exists import CustomerNotFoundERR


def customer_make_active(user: UserModel) -> None:
    if user.status != UserStatusENUM.PENDING_VERIFICATION:
        raise CustomerNotFoundERR()

    user.status = UserStatusENUM.ACTIVE
    user.created_at = datetime.now(timezone.utc)