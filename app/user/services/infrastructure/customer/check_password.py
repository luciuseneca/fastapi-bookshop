from asyncio import get_running_loop
from concurrent.futures import ThreadPoolExecutor

import bcrypt

from app.user.services.domain.customer.validate.password import BCRYPT_MAX_PASSWORD_BYTES


_bcrypt_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bcrypt")


def user_hash_password(password: str) -> str:
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
    return hashed.decode("utf-8")


def user_check_password(client_password: str, hashed_password: str | None) -> bool:
    if not hashed_password or len(client_password) > BCRYPT_MAX_PASSWORD_BYTES:
        return False

    try:
        password = client_password.encode("utf-8")
        if len(password) > BCRYPT_MAX_PASSWORD_BYTES:
            return False
        return bcrypt.checkpw(password, hashed_password.encode("utf-8"))
    except ValueError:
        return False


async def user_hash_password_async(password: str) -> str:
    return await get_running_loop().run_in_executor(_bcrypt_pool, user_hash_password, password)


async def user_check_password_async(client_password: str, hashed_password: str | None) -> bool:
    return await get_running_loop().run_in_executor(
        _bcrypt_pool, user_check_password, client_password, hashed_password,
    )
