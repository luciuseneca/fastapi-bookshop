from app.shared.exception import AppException

class ChatNotFound(AppException):
    msg = "chat not found or closed"
    code = 404


class ChatNotQueued(AppException):
    msg = "chat is not waiting for a manager"
    code = 409
