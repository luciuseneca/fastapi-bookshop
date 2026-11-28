from app.user.db.postgres.models import UserModel

def is_customer_found(user: UserModel) -> bool:
    return user is not None


def is_customer_not_found(user: UserModel) -> bool:
    return user is None