import logging
from collections import Counter
from time import monotonic

from sqlalchemy.exc import DBAPIError

from app.order.db.errors import classify_db_error
from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.order.observability import log_order_event, log_order_metric
from app.product.db.postgres.models.book import BookModel
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO

logger = logging.getLogger(__name__)


async def lock_order_books(
    order: OrderModel, book_repository: BookSQLAlchemyREPO,
) -> tuple[Counter[int], dict[int, BookModel]]:
    quantities: Counter[int] = Counter()
    for item in order.items:
        quantities[item.book_id] += item.quantity

    started = monotonic()
    try:
        books = await book_repository.get_list_by_ids_for_update(sorted(quantities), nowait=False)
    except DBAPIError as exc:
        reason, sqlstate = classify_db_error(exc)
        if sqlstate in {"55P03", "40P01"}:
            log_order_metric(logger, "checkout_stock_lock_conflicts_total", 1, source="reconciliation", sqlstate=sqlstate)
        log_order_event(
            logger, "stock_lock", outcome="database_failure", order_id=order.id,
            payment_id=order.payment.id, reason=reason, sqlstate=sqlstate, level=logging.WARNING,
        )
        raise
    finally:
        log_order_metric(logger, "checkout_stock_lock_duration_seconds", monotonic() - started, source="reconciliation")
    return quantities, {book.id: book for book in books}


async def cancel_checkout_reservation(order: OrderModel, book_repository: BookSQLAlchemyREPO) -> None:
    quantities, books = await lock_order_books(order, book_repository)
    for book_id, quantity in quantities.items():
        books[book_id].quantity += quantity

    order.status = OrderStatusENUM.CANCELED
    order.payment.status = PaymentStatusENUM.FAILED
    order.payment.stripe_checkout_request = None
    order.payment.stripe_checkout_url = None
