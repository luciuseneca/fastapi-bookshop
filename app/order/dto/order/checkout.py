import json
from dataclasses import dataclass
from hashlib import sha256

from app.order.api.requests.order.create import OrderCreateREQT
from app.order.db.models.order import OrderStatusENUM, PaymentMethodENUM, PaymentStatusENUM


@dataclass(frozen=True, slots=True)
class CheckoutResultDTO:
    order_id: int
    payment_id: int
    stripe_checkout_url: str | None
    order_status: OrderStatusENUM
    payment_status: PaymentStatusENUM


def checkout_request_fingerprint(
    order_data: OrderCreateREQT | None,
    payment_method: PaymentMethodENUM,
) -> str:
    # None означает покупку из корзины. Её снимок хранится в позициях заказа.
    items = None if order_data is None else sorted(
        (item.book_id, item.quantity) for item in order_data.items
    )
    payload = json.dumps([payment_method.value, items], separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()
