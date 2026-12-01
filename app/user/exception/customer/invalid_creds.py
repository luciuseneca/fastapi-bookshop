from app.shared.exception import AppException

class CustomerInvalidCredentialsERR(AppException):
    msg = "invalid credentials provided"
    code = 401
    error_code = "invalid_credentials"


class CustomerInvalidEmailERR(AppException):
    msg = 'invalid email address or local part length (expected 3 to 50 characters)'
    code = 400


class CustomerInvalidNameERR(AppException):
    msg = 'username must be at least 3 and no more than 20 characters long'
    code = 400


class CustomerInvalidPasswordERR(AppException):
    msg = (
        "the password must be between 8 and 70 characters and at most 72 UTF-8 bytes. "
        "It must contain uppercase and lowercase letters, a number, and a special character (#?!@$%^&*-)"
    )
    code = 400
