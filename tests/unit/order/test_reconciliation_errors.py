from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DBAPIError

from app.order.db.errors import classify_db_error


@pytest.mark.parametrize(
    ("code_field", "code", "invalidated", "expected"),
    [
        ("sqlstate", "55P03", False, ("lock_unavailable", "55P03")),
        ("pgcode", "40P01", False, ("deadlock", "40P01")),
        ("sqlstate", "40001", False, ("serialization_failure", "40001")),
        ("sqlstate", "08006", False, ("connection_failure", "08006")),
        ("sqlstate", None, True, ("connection_failure", None)),
        ("sqlstate", "23505", False, ("constraint_violation", "23505")),
        ("sqlstate", "57014", False, ("query_canceled", "57014")),
        ("sqlstate", "XX000", False, ("database_error", "XX000")),
        ("sqlstate", "invalid code\n55P03", False, ("database_error", None)),
    ],
)
def test_classify_db_error_distinguishes_postgres_failures(code_field, code, invalidated, expected):
    driver_error = SimpleNamespace(**{code_field: code})
    exc = DBAPIError(None, None, driver_error, connection_invalidated=invalidated)
    assert classify_db_error(exc) == expected
