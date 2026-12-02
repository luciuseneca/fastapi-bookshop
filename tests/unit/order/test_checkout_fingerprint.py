from app.order.api.requests.order.create import OrderCreateREQT, OrderItemREQT
from app.order.db.models.order import PaymentMethodENUM
from app.order.dto.order.checkout import checkout_request_fingerprint


def test_checkout_request_fingerprint_ignores_item_order_only():
    first = OrderItemREQT(book_id=10, quantity=2)
    second = OrderItemREQT(book_id=20, quantity=4)
    order = OrderCreateREQT(items=[first, second])
    reordered = OrderCreateREQT(items=[second, first])
    changed = OrderCreateREQT(items=[first, OrderItemREQT(book_id=20, quantity=5)])
    method = PaymentMethodENUM.CARD

    fingerprint = checkout_request_fingerprint(order, method)

    assert fingerprint == checkout_request_fingerprint(reordered, method)
    assert fingerprint != checkout_request_fingerprint(changed, method)
    assert fingerprint != checkout_request_fingerprint(order, PaymentMethodENUM.PAYPAL)
    assert fingerprint != checkout_request_fingerprint(None, method)
