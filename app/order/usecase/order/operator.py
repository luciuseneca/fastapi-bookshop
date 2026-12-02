from app.order.db.models.fulfillment import OPERATOR_REASON_MAX_LENGTH


class OperatorTargetNotFound(Exception):
    pass


class OperatorActionConflict(Exception):
    pass


class InvalidOperatorReason(ValueError):
    pass


def normalize_operator_reason(reason: str) -> str:
    reason = reason.strip()
    if not reason or len(reason) > OPERATOR_REASON_MAX_LENGTH or "\x00" in reason:
        raise InvalidOperatorReason(f"Enter a reason of 1 to {OPERATOR_REASON_MAX_LENGTH} characters.")
    return reason
