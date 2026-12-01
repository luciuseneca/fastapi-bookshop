from app.shared.exception import AppException

class OtpNotExpiredERR(AppException):
    msg = "a confirmation request is already active"
    code = 409
    error_code = "otp_attempt_active"

    def __init__(self, retry_after: int | None = None):
        self.retry_after = retry_after


class OtpExpiredERR(AppException):
    msg = 'the confirmation code expired'
    code = 400
    error_code = 'otp_expired'
