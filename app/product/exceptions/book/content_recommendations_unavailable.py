from app.shared.exception import AppException


class BookContentRecommendationsUnavailableERR(AppException):
    msg = "book content recommendations unavailable"
    code = 503
