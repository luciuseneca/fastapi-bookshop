import re

from sqlalchemy.exc import DBAPIError


def classify_db_error(exc: DBAPIError) -> tuple[str, str | None]:
    code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    sqlstate = code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9]{5}", code) else None
    if exc.connection_invalidated or (sqlstate and sqlstate.startswith("08")):
        return "connection_failure", sqlstate
    if sqlstate and sqlstate.startswith("23"):
        return "constraint_violation", sqlstate
    reason = {
        "55P03": "lock_unavailable",
        "40P01": "deadlock",
        "40001": "serialization_failure",
        "57014": "query_canceled",
    }.get(sqlstate, "database_error")
    return reason, sqlstate
