from app.shared.exception import AppException


class OtpIssueLimitERR(AppException):
    msg = "too many confirmation codes requested, try again later"
    code = 429


class OtpAttemptsLimitERR(AppException):
    msg = "too many incorrect confirmation attempts, request a new code"
    code = 429
