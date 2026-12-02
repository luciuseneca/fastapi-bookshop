import json
import logging


def log_order_event(
    logger: logging.Logger,
    transition: str,
    *,
    outcome: str,
    order_id: int | None = None,
    payment_id: int | None = None,
    event_id: str | None = None,
    reason: str | None = None,
    sqlstate: str | None = None,
    level: int = logging.INFO,
) -> None:
    fields = {
        "event": "order_transition",
        "transition": transition,
        "outcome": outcome,
        "order_id": order_id,
        "payment_id": payment_id,
        "event_id": event_id,
        "reason": reason,
        "sqlstate": sqlstate,
    }
    logger.log(level, "%s", json.dumps({key: value for key, value in fields.items() if value is not None}))


def log_order_metric(
    logger: logging.Logger, name: str, value: float, **labels: str,
) -> None:
    logger.info("%s", json.dumps({"event": "order_metric", "name": name, "value": value, "labels": labels}))
