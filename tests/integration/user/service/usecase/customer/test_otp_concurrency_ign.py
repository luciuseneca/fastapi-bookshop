import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.base import get_settings
from app.core.config.user.jwt.refresh_session_time import jwt_refresh_user_sessions_conf
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.user.api.requests.customer.auth import CustomerAuthConfirmREQT
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.user.dto.jwt.pair import JWTTokensDTO
from app.user.db.postgres.models import UserStatusENUM
from app.user.dto.otp.base import OtpAttempt, OtpDTO, OtpPurpose
from app.user.exception.customer.exists import CustomerAlreadyExistsERR
from app.user.exception.otp import (
    OtpAttemptsLimitERR,
    OtpExpiredERR,
    OtpInvalidERR,
    OtpIssueLimitERR,
    OtpNotExpiredERR,
)
from app.user.services.usecase.customer import authentication
from app.user.services.usecase.customer.authentication import CustomerAuthenticationUC
from app.user.services.usecase.customer.authorization import CustomerAuthorizationUC


@pytest.mark.asyncio
async def test_login_issues_one_email_and_consumes_otp_once(
    customer_login_reqt, customer_db, otp_auth_session,
    jwt_refresh_session, jwt_generator, redis_connection, monkeypatch,
):
    queue = AsyncMock()
    monkeypatch.setattr(authentication.send_otp_email, "kiq", queue)
    repository = AsyncMock(spec=CustomerSQLAlchemyREPO)
    repository.get_by_email_and_active.return_value = customer_db
    settings = get_settings()
    issuer = CustomerAuthenticationUC(AsyncMock(), repository, otp_auth_session, settings)
    verifier = CustomerAuthorizationUC(
        AsyncMock(), repository, otp_auth_session, jwt_refresh_session, jwt_generator, settings,
    )

    issued = await asyncio.gather(
        issuer.login(customer_login_reqt), issuer.login(customer_login_reqt),
        return_exceptions=True,
    )
    [attempt] = [result for result in issued if isinstance(result, OtpAttempt)]
    session_id = attempt.session_id
    assert sum(isinstance(result, OtpNotExpiredERR) for result in issued) == 1
    queue.assert_awaited_once()

    otp = await otp_auth_session.get(session_id)
    request = CustomerAuthConfirmREQT(session_id=session_id, otp=otp.code)
    confirmed = await asyncio.gather(
        verifier.login_confirm(request), verifier.login_confirm(request),
        return_exceptions=True,
    )
    assert sum(isinstance(result, JWTTokensDTO) for result in confirmed) == 1
    assert sum(isinstance(result, OtpExpiredERR) for result in confirmed) == 1
    assert await redis_connection.zcard(jwt_refresh_user_sessions_conf(customer_db.id)) == 1


@pytest.mark.asyncio
async def test_concurrent_replays_of_same_login_key_queue_once(
    customer_login_reqt, customer_db, otp_auth_session, monkeypatch,
):
    async def delayed_publication(session_id):
        await asyncio.sleep(0.1)

    queue = AsyncMock(side_effect=delayed_publication)
    monkeypatch.setattr(authentication.send_otp_email, "kiq", queue)
    repository = AsyncMock(spec=CustomerSQLAlchemyREPO)
    repository.get_by_email_and_active.return_value = customer_db
    issuer = CustomerAuthenticationUC(AsyncMock(), repository, otp_auth_session, get_settings())
    key = uuid4()
    first, second = await asyncio.gather(
        issuer.login(customer_login_reqt, key),
        issuer.login(customer_login_reqt, key),
    )
    assert first.session_id == second.session_id
    queue.assert_awaited_once_with(str(first.session_id))


@pytest.mark.asyncio
async def test_otp_attempts_and_issuance_window_are_atomic(
    otp_auth_session, redis_connection, monkeypatch,
):
    otp = OtpDTO(
        owner="Reader@Example.org",
        purpose=OtpPurpose.LOGIN,
        code="012345",
        ttl=120,
        session_id=uuid4(),
    )
    settings = otp_auth_session.settings.model_copy(update={"max_attempts": 5, "issue_limit": 3})
    monkeypatch.setattr(otp_auth_session, "settings", settings)
    await otp_auth_session.create(otp)
    with pytest.raises(OtpNotExpiredERR):
        await otp_auth_session.create(replace(otp, owner=otp.owner.lower(), session_id=uuid4()))

    registration = replace(otp, purpose=OtpPurpose.REGISTER, session_id=uuid4())
    await otp_auth_session.create(registration)
    with pytest.raises(OtpExpiredERR):
        await otp_auth_session.get_owner(otp.session_id, OtpPurpose.REGISTER)
    with pytest.raises(OtpExpiredERR):
        await otp_auth_session.verify_and_consume(
            otp.session_id, otp.owner, OtpPurpose.REGISTER, otp.code,
        )

    session_key = otp_auth_session._get_session_key(otp.session_id)
    active_key, issued_key = otp_auth_session._get_owner_keys(otp.owner, otp.purpose)
    expires_at = await redis_connection.pexpiretime(session_key)
    assert expires_at == await redis_connection.pexpiretime(active_key)
    with pytest.raises(OtpInvalidERR):
        await otp_auth_session.verify_and_consume(otp.session_id, otp.owner, otp.purpose, "000000")
    assert await redis_connection.pexpiretime(session_key) == expires_at
    assert await redis_connection.hget(session_key, "attempts") == "1"

    limited = await asyncio.gather(*(
        otp_auth_session.verify_and_consume(otp.session_id, otp.owner, otp.purpose, "000000")
        for _ in range(settings.max_attempts + 1)
    ), return_exceptions=True)
    assert sum(isinstance(result, OtpInvalidERR) for result in limited) == settings.max_attempts - 2
    assert sum(isinstance(result, OtpAttemptsLimitERR) for result in limited) == 1
    assert sum(isinstance(result, OtpExpiredERR) for result in limited) == 2

    with pytest.raises(OtpExpiredERR):
        await otp_auth_session.verify_and_consume(otp.session_id, otp.owner, otp.purpose, otp.code)
    await otp_auth_session.verify_and_consume(
        registration.session_id, registration.owner, registration.purpose, registration.code,
    )

    original_window_end = await redis_connection.pexpiretime(issued_key)
    for _ in range(settings.issue_limit - 1):
        new_otp = replace(otp, session_id=uuid4())
        await otp_auth_session.create(new_otp)
        await otp_auth_session.cancel(otp)
        await otp_auth_session.verify_and_consume(
            new_otp.session_id, new_otp.owner, new_otp.purpose, new_otp.code,
        )

    assert await redis_connection.pexpiretime(issued_key) == original_window_end
    new_otp = replace(otp, session_id=uuid4())
    with pytest.raises(OtpIssueLimitERR):
        await otp_auth_session.create(new_otp)
    await redis_connection.pexpire(issued_key, 0)
    await otp_auth_session.create(new_otp)
    await redis_connection.pexpire(otp_auth_session._get_session_key(new_otp.session_id), 0)
    await redis_connection.pexpire(active_key, 0)
    with pytest.raises(OtpExpiredERR):
        await otp_auth_session.verify_and_consume(
            new_otp.session_id, new_otp.owner, new_otp.purpose, new_otp.code,
        )
    await otp_auth_session.create(replace(otp, session_id=uuid4()))


@pytest.mark.asyncio
async def test_registration_confirmation_serializes_with_new_registration(
    engine, setup_db, customer_register_reqt, otp_auth_session,
    jwt_refresh_session, jwt_generator, monkeypatch,
):
    queue = AsyncMock()
    monkeypatch.setattr(authentication.send_otp_email, "kiq", queue)
    settings = get_settings()
    suffix = uuid4().hex[:12]
    request = customer_register_reqt.model_copy(
        update={"email": f"reader-{suffix}@example.org", "username": f"reader-{suffix}"},
    )

    async with (
        AsyncSession(engine, expire_on_commit=False) as first_session,
        AsyncSession(engine, expire_on_commit=False) as verify_session,
        AsyncSession(engine, expire_on_commit=False) as next_session,
    ):
        first = CustomerAuthenticationUC(
            SQLAlchemyTransaction(first_session), CustomerSQLAlchemyREPO(first_session),
            otp_auth_session, settings,
        )
        verify_repo = CustomerSQLAlchemyREPO(verify_session)
        verifier = CustomerAuthorizationUC(
            SQLAlchemyTransaction(verify_session), verify_repo, otp_auth_session,
            jwt_refresh_session, jwt_generator, settings,
        )
        next_repo = CustomerSQLAlchemyREPO(next_session)
        next_issue = CustomerAuthenticationUC(
            SQLAlchemyTransaction(next_session), next_repo, otp_auth_session, settings,
        )
        key = uuid4()
        attempt = await first.register(request, key)
        otp = await otp_auth_session.get(attempt.session_id)
        confirm_request = CustomerAuthConfirmREQT(session_id=attempt.session_id, otp=otp.code)

        ready_to_save = asyncio.Event()
        allow_save = asyncio.Event()
        next_started = asyncio.Event()
        save = verify_repo.save
        lock_registration = next_repo.lock_registration

        async def pause_save(user):
            ready_to_save.set()
            await allow_save.wait()
            return await save(user)

        async def announce_lock(email):
            next_started.set()
            await lock_registration(email)

        monkeypatch.setattr(verify_repo, "save", pause_save)
        monkeypatch.setattr(next_repo, "lock_registration", announce_lock)
        confirm_task = asyncio.create_task(verifier.register_confirm(confirm_request))
        next_task = None
        try:
            await asyncio.wait_for(ready_to_save.wait(), 5)
            next_task = asyncio.create_task(
                next_issue.register(request.model_copy(update={"username": f"other-{suffix}"})),
            )
            await asyncio.wait_for(next_started.wait(), 5)
            completed, _ = await asyncio.wait({next_task}, timeout=0.1)
            assert not completed
        finally:
            allow_save.set()
            tasks = [confirm_task] if next_task is None else [confirm_task, next_task]
            results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)

        assert isinstance(results[0], JWTTokensDTO)
        assert isinstance(results[1], CustomerAlreadyExistsERR)
        queue.assert_awaited_once()
        user = await next_repo.get_by_email(request.email)
        assert user.status == UserStatusENUM.ACTIVE
        assert user.username == request.username
        replay = await first.register(request, key)
        assert replay == OtpAttempt(attempt.session_id, expires_in=0)
        queue.assert_awaited_once()
