import re

BCRYPT_MAX_PASSWORD_BYTES = 72
_CUSTOMER_PASSWORD_PATTERN = re.compile(
    r"^(?=.*?[A-Z])(?=.*?[a-z])(?=.*?[0-9])(?=.*?[#?!@$%^&*-]).{8,70}$"
)


def is_valid_customer_password(password: str) -> bool:
    if len(password) > BCRYPT_MAX_PASSWORD_BYTES or _CUSTOMER_PASSWORD_PATTERN.match(password) is None:
        return False

    try:
        return len(password.encode("utf-8")) <= BCRYPT_MAX_PASSWORD_BYTES
    except UnicodeEncodeError:
        return False
