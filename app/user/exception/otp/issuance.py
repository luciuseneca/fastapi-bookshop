from app.shared.exception import AppException


class OtpIdempotencyConflictERR(AppException):
    msg = "this idempotency key belongs to a different authentication request"
    code = 409
    error_code = "otp_idempotency_conflict"

    def __init__(self, retry_after: int | None = None):
        self.retry_after = retry_after


class OtpDeliveryUnavailableERR(AppException):
    msg = "could not queue the confirmation email, retry the same request"
    code = 503
    error_code = "otp_delivery_unavailable"
    retry_after = 1
