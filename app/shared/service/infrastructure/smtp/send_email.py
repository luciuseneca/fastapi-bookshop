import errno
import smtplib
import socket
import ssl
from contextlib import suppress
from email.mime.text import MIMEText
from urllib.parse import urlparse

from app.core.config.base import get_settings
from app.core.config.shared.smtp.gmail_metadata import (
    GMAIL_LETTER_FROM,
    GMAIL_LETTER_TO,
    GMAIL_SUBJECT,
)

SMTP_TIMEOUT_SECONDS = 10
TEMPORARY_NETWORK_ERRORS = {
    errno.EHOSTUNREACH,
    errno.ENETDOWN,
    errno.ENETUNREACH,
    errno.ETIMEDOUT,
}


class EmailDeliveryError(Exception):
    pass


class TemporaryEmailDeliveryError(EmailDeliveryError):
    pass


def _is_temporary(error: OSError) -> bool:
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return any(400 <= code < 500 for code, _ in error.recipients.values())
    if isinstance(error, smtplib.SMTPResponseException):
        return 400 <= error.smtp_code < 500
    if isinstance(error, socket.gaierror):
        return error.errno == socket.EAI_AGAIN
    if isinstance(error, (
        smtplib.SMTPServerDisconnected, TimeoutError, ConnectionError, ssl.SSLEOFError,
    )):
        return True
    return error.errno in TEMPORARY_NETWORK_ERRORS


def send_letter_to_email(
    body: str,
    subject: str,
    send_from: str,
    send_to: str,
) -> None:
    msg = MIMEText(body, _charset="utf-8")
    msg[GMAIL_SUBJECT] = subject
    msg[GMAIL_LETTER_FROM] = send_from
    msg[GMAIL_LETTER_TO] = send_to

    parsed = urlparse(get_settings().smtp.dsn)
    smtp_host = parsed.hostname
    smtp_port = parsed.port or (465 if parsed.scheme == "smtps" else 587)
    smtp_user = parsed.username
    smtp_pass = parsed.password

    smtp = None
    try:
        if parsed.scheme == "smtps":
            smtp = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
        else:
            smtp = smtplib.SMTP(smtp_host, smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
            smtp.starttls()

        if smtp_user and smtp_pass:
            smtp.login(smtp_user, smtp_pass)

        smtp.sendmail(msg[GMAIL_LETTER_FROM], [msg[GMAIL_LETTER_TO]], msg.as_string())
    except OSError as error:
        # SMTP replies may contain addresses or message contents.
        if _is_temporary(error):
            raise TemporaryEmailDeliveryError("Temporary SMTP delivery failure") from None
        raise EmailDeliveryError("SMTP delivery failed") from None
    finally:
        if smtp is not None:
            with suppress(OSError):
                smtp.quit()
            with suppress(OSError):
                smtp.close()
