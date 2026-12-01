from app.shared.exception import AppException


class OtpIssueLimitERR(AppException):
    msg = "too many confirmation codes requested, try again later"
    code = 429
    error_code = "otp_issue_limit"

    def __init__(self, retry_after: int | None = None):
        self.retry_after = retry_after


class OtpAttemptsLimitERR(AppException):
    msg = "too many incorrect confirmation attempts, request a new code"
    code = 429
    error_code = "otp_attempt_limit"
