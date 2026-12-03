from app.shared.exception import AppException

class ChatNotFound(AppException):
    msg = "chat not found or closed"
    code = 404


class SupportOrderNotFound(AppException):
    msg = "Заказ не найден."
    code = 404


class SupportHandoffConflict(AppException):
    msg = "Предыдущее описание уже отправлено. Откройте новое обращение, чтобы отправить дополнение."
    code = 409


class ChatNotQueued(AppException):
    msg = "chat is not waiting for a manager"
    code = 409
