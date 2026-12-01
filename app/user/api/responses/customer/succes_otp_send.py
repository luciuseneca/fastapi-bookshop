from app.user.dto.otp.base import OtpAttempt


def succes_otp_sending_to_email_resp(attempt: OtpAttempt):
    return {
        "success": "confirmation email request accepted",
        "session_id": attempt.session_id,
        "expires_in": attempt.expires_in,
        "retry_after": attempt.expires_in,
    }
