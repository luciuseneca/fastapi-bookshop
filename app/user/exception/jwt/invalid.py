from app.shared.exception import AppException

class JwtInvalidERR(AppException):
    msg = "token is invalid"
    code = 403
    error_code = "jwt_invalid"


class JwtTypeInvalidERR(AppException):
    msg = "token type is invalid"
    code = 401
    error_code = "jwt_type_invalid"


class JwtInvalidFormatERR(AppException):
    msg = "token is not JWT format"
    code = 401
    error_code = "jwt_invalid_format"
