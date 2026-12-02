from hmac import compare_digest
from secrets import token_urlsafe

from starlette.exceptions import HTTPException
from starlette.requests import Request

from app.order.db.models.fulfillment import OPERATOR_REASON_MAX_LENGTH


def operator_details_context(request: Request) -> dict:
    token = None
    if "session" in request.scope and request.session.get("admin_id"):
        token = request.session.setdefault("order_operator_csrf_token", token_urlsafe(32))
    return {"operator_csrf_token": token, "operator_reason_max_length": OPERATOR_REASON_MAX_LENGTH}


async def read_operator_action(request: Request) -> tuple[int, str]:
    if "session" not in request.scope or not request.session.get("admin_id"):
        raise HTTPException(403, "Administrator session required.")

    async with request.form() as form:
        token = form.get("csrf_token")
        reason = form.get("reason")

    expected = request.session.get("order_operator_csrf_token")
    if not expected or not isinstance(token, str) or not compare_digest(token.encode(), expected.encode()):
        raise HTTPException(403, "Invalid CSRF token.")
    if not isinstance(reason, str):
        raise HTTPException(400, "A reason is required.")

    return int(request.session["admin_id"]), reason
