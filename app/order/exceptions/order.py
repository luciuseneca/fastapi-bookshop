from app.shared.exception import AppException

class CartEmptyERR(AppException):
    msg = "cart is empty"
    code = 400


class BooksBusyERR(AppException):
    msg = "these books are being purchased right now, please try again"
    code = 409


class CheckoutIntentConflictERR(AppException):
    msg = "idempotency key was already used for a different checkout request"
    code = 409
    error_code = "checkout_idempotency_conflict"


class OrderItemsLimitExceededERR(AppException):
    msg = "items count must be between 1 and 10"
    code = 400


class OrderQuantityInvalidERR(AppException):
    msg = "quantity must be positive"
    code = 400


class OrderDuplicateBookERR(AppException):
    msg = "each book must appear only once in the order"
    code = 400
    error_code = "checkout_duplicate_book"


class OrderQuantityLimitExceededERR(AppException):
    code = 400
    error_code = "checkout_quantity_limit"

    def __init__(self, unit_limit: int):
        super().__init__(msg=f"an order can contain up to {unit_limit} books")


class CheckoutReservationLimitERR(AppException):
    msg = "too many books or orders reserved; finish an existing checkout or wait until a reservation is released"
    code = 409
    error_code = "checkout_reservation_limit"


class OrderAmountOutOfRangeERR(AppException):
    msg = "order total is outside the supported range"
    code = 400
    error_code = "checkout_amount_out_of_range"


class OrderBookNotAvailableERR(AppException):
    msg = "book is not available"
    code = 409
    error_code = "checkout_stock_unavailable"

    def __init__(self, book_id: int | None = None):
        if book_id is not None:
            super().__init__(msg=f"book {book_id} is not available")
        else:
            super().__init__()
