import logging
import smtplib
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, call
from uuid import uuid4

import pytest
from taskiq.middlewares import SmartRetryMiddleware
from taskiq.message import TaskiqMessage
from taskiq.result import TaskiqResult

from app.shared.service.infrastructure.smtp import send_email
from app.shared.service.infrastructure.smtp.send_email import (
    EmailDeliveryError,
    TemporaryEmailDeliveryError,
)
from app.shared.service.infrastructure.taskiq.broker import taskiq_broker
from app.user.dto.otp.base import OtpDTO, OtpPurpose
from app.user.services.infrastructure.taskiq.tasks.otp import send_otp_to_email


@pytest.fixture
def delivery_dependencies(monkeypatch):
    otp = OtpDTO("customer@example.org", OtpPurpose.LOGIN, "123456", 300, uuid4())
    otp_sessions = SimpleNamespace(get=AsyncMock(return_value=otp))
    redis = SimpleNamespace(
        string=SimpleNamespace(add=AsyncMock(return_value=True), get=AsyncMock()),
        eval=AsyncMock(),
    )
    settings = SimpleNamespace(
        otp=SimpleNamespace(key="otp:", ttl=300),
        smtp=SimpleNamespace(default_email="bookshop@example.org"),
    )
    smtp = Mock()
    monkeypatch.setattr(send_otp_to_email, "send_letter_to_email", smtp)
    return otp, otp_sessions, redis, settings, smtp


@pytest.mark.asyncio
async def test_expired_otp_is_not_delivered(delivery_dependencies):
    otp, otp_sessions, redis, settings, smtp = delivery_dependencies
    otp_sessions.get.return_value = None

    await send_otp_to_email._deliver_otp(otp.session_id, otp_sessions, redis, settings)

    smtp.assert_not_called()
    redis.eval.assert_awaited_once_with(ANY, keys=[ANY], args=[ANY, "", 300])


@pytest.mark.asyncio
async def test_otp_retry_uses_the_same_code_and_success_deduplicates(delivery_dependencies):
    otp, otp_sessions, redis, settings, smtp = delivery_dependencies
    smtp.side_effect = [TemporaryEmailDeliveryError(), None]
    redis.string.add.side_effect = [True, True, False]
    redis.string.get.return_value = "sent"

    with pytest.raises(TemporaryEmailDeliveryError):
        await send_otp_to_email._deliver_otp(otp.session_id, otp_sessions, redis, settings)
    await send_otp_to_email._deliver_otp(otp.session_id, otp_sessions, redis, settings)
    await send_otp_to_email._deliver_otp(otp.session_id, otp_sessions, redis, settings)

    assert smtp.call_count == 2
    assert smtp.call_args_list[0] == smtp.call_args_list[1]
    assert otp.code in smtp.call_args.kwargs["body"]
    assert otp.owner == smtp.call_args.kwargs["send_to"]
    redis.eval.assert_has_awaits([
        call(ANY, keys=[ANY], args=[ANY, "", 300]),
        call(ANY, keys=[ANY], args=[ANY, "sent", 300]),
    ])


@pytest.mark.asyncio
async def test_in_progress_delivery_is_retried_without_sending(delivery_dependencies):
    otp, otp_sessions, redis, settings, smtp = delivery_dependencies
    redis.string.add.return_value = False
    redis.string.get.return_value = str(uuid4())

    with pytest.raises(TemporaryEmailDeliveryError):
        await send_otp_to_email._deliver_otp(otp.session_id, otp_sessions, redis, settings)

    smtp.assert_not_called()


@pytest.mark.asyncio
async def test_legacy_task_requires_an_active_session_with_the_same_code(delivery_dependencies):
    otp, otp_sessions, *_ = delivery_dependencies
    otp_sessions.get_by_owner = AsyncMock(side_effect=[otp, None, otp])

    assert await send_otp_to_email._find_legacy_session(otp_sessions, otp.owner, "000000") is None
    assert await send_otp_to_email._find_legacy_session(otp_sessions, otp.owner, otp.code) == otp.session_id


@pytest.mark.parametrize("scheme,port,connection_type", [
    ("smtps", 465, "SMTP_SSL"),
    ("smtp", 587, "SMTP"),
])
def test_smtp_connections_have_a_timeout(monkeypatch, caplog, scheme, port, connection_type):
    settings = SimpleNamespace(smtp=SimpleNamespace(dsn=f"{scheme}://smtp.example.org"))
    monkeypatch.setattr(send_email, "get_settings", lambda: settings)
    connection = Mock()
    monkeypatch.setattr(smtplib, connection_type, connection)

    with caplog.at_level(logging.INFO, logger=send_email.__name__):
        send_email.send_letter_to_email("body", "subject", "from@example.org", "to@example.org")

    assert "smtp_delivery_attempt operation_id=" in caplog.text
    assert "outcome=sent duration_ms=" in caplog.text
    assert "from@example.org" not in caplog.text
    assert "to@example.org" not in caplog.text
    connection.assert_called_once_with("smtp.example.org", port, timeout=send_email.SMTP_TIMEOUT_SECONDS)
    connection.return_value.sendmail.assert_called_once()
    connection.return_value.close.assert_called_once()


@pytest.mark.parametrize("smtp_error,error_type", [
    (smtplib.SMTPDataError(451, b"internal-diagnostic"), TemporaryEmailDeliveryError),
    (smtplib.SMTPServerDisconnected("internal-diagnostic"), TemporaryEmailDeliveryError),
    (TimeoutError("internal-diagnostic"), TemporaryEmailDeliveryError),
    (smtplib.SMTPRecipientsRefused({"to@example.org": (450, b"internal-diagnostic")}),
     TemporaryEmailDeliveryError),
    (smtplib.SMTPRecipientsRefused({"to@example.org": (550, b"internal-diagnostic")}), EmailDeliveryError),
    (smtplib.SMTPAuthenticationError(535, b"internal-diagnostic"), EmailDeliveryError),
    (UnicodeEncodeError("ascii", "\u0130", 0, 1, "internal-diagnostic"), EmailDeliveryError),
])
def test_smtp_errors_are_classified_and_sanitized(monkeypatch, caplog, smtp_error, error_type):
    settings = SimpleNamespace(smtp=SimpleNamespace(dsn="smtp://smtp.example.org"))
    monkeypatch.setattr(send_email, "get_settings", lambda: settings)
    smtp = Mock()
    monkeypatch.setattr(smtplib, "SMTP", smtp)
    smtp.return_value.sendmail.side_effect = smtp_error

    with pytest.raises(error_type) as caught:
        send_email.send_letter_to_email("body", "subject", "from@example.org", "to@example.org")

    assert type(caught.value) is error_type
    assert "internal-diagnostic" not in str(caught.value)
    assert "to@example.org" not in str(caught.value)
    outcome = "temporary_failure" if error_type is TemporaryEmailDeliveryError else "permanent_failure"
    assert "smtp_delivery_attempt operation_id=" in caplog.text
    assert f"outcome={outcome} duration_ms=" in caplog.text
    assert "internal-diagnostic" not in caplog.text
    assert "to@example.org" not in caplog.text


@pytest.mark.asyncio
async def test_taskiq_retries_only_temporary_delivery_errors_with_increasing_delays(monkeypatch):
    middleware = next(m for m in taskiq_broker.middlewares if isinstance(m, SmartRetryMiddleware))
    retry = AsyncMock()
    monkeypatch.setattr(middleware, "on_send", retry)
    task = send_otp_to_email.send_otp_email
    message = TaskiqMessage(
        task_id="delivery-test", task_name=task.task_name, labels=task.labels.copy(),
        args=[str(uuid4())], kwargs={},
    )
    result = TaskiqResult(is_err=True, log=None, return_value=None, execution_time=0)
    for middleware in taskiq_broker.middlewares:
        await middleware.on_error(message, result, EmailDeliveryError())
    retry.assert_not_awaited()

    for attempt in range(task.labels["max_retries"]):
        message.labels["_retries"] = attempt
        for middleware in taskiq_broker.middlewares:
            await middleware.on_error(message, result, TemporaryEmailDeliveryError())
        if retry.await_count:
            message.labels["delay"] = retry.await_args.args[2]

    assert [attempt.args[2] for attempt in retry.await_args_list] == [10, 20, 60]
