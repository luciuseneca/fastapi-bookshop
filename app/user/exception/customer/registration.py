from app.shared.exception import AppException


class RegistrationConfirmedSignInERR(AppException):
    msg = "Registration confirmed. Please sign in to your account."
    code = 503
    error_code = "registration_confirmed_sign_in"
