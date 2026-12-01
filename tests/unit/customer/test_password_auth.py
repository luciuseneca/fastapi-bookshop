from threading import get_ident

import bcrypt
import pytest

from app.user.api.requests.customer.login import CustomerLoginREQT
from app.user.api.requests.customer.register import CustomerRegisterREQT
from app.user.exception.customer.invalid_creds import CustomerInvalidPasswordERR
from app.user.services.infrastructure.customer.check_password import (
    user_check_password_async,
    user_hash_password_async,
)


@pytest.mark.parametrize("request_type", [CustomerRegisterREQT, CustomerLoginREQT])
def test_customer_password_within_bcrypt_byte_limit(request_type):
    password = "Aa1!" + "я" * 34
    fields = {"email": "reader@example.org", "username": "reader"}

    assert len(password.encode("utf-8")) == 72
    assert request_type(password=password, **fields).password == password

    with pytest.raises(CustomerInvalidPasswordERR):
        request_type(password=password + "a", **fields)


@pytest.mark.asyncio
async def test_bcrypt_hash_and_check_run_off_the_event_loop(monkeypatch):
    salt = bcrypt.gensalt(rounds=4)
    hashpw = bcrypt.hashpw
    checkpw = bcrypt.checkpw
    event_loop_thread = get_ident()

    def hash_in_worker(password, salt):
        assert get_ident() != event_loop_thread
        return hashpw(password, salt)

    def check_in_worker(password, hashed_password):
        assert get_ident() != event_loop_thread
        return checkpw(password, hashed_password)

    monkeypatch.setattr(bcrypt, "gensalt", lambda: salt)
    monkeypatch.setattr(bcrypt, "hashpw", hash_in_worker)
    monkeypatch.setattr(bcrypt, "checkpw", check_in_worker)

    password = "Aa1!" + "я" * 34
    hashed_password = await user_hash_password_async(password)

    assert await user_check_password_async(password, hashed_password)
    assert not await user_check_password_async(password + "a", hashed_password)
    assert not await user_check_password_async(password, "invalid bcrypt hash")
    assert not await user_check_password_async(password, None)
