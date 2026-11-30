from app.user.db.postgres.models import UserModel, UserStatusENUM

def is_customer_active(user: UserModel) -> bool:
    return user.status == UserStatusENUM.ACTIVE
