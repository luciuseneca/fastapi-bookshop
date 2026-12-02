import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from app.order.db.errors import classify_db_error
from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutResultDTO
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.observability import log_order_event, log_order_metric
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway, StripeCheckoutRejected
from app.order.usecase.order.checkout_stock import cancel_checkout_reservation
from app.order.usecase.order.reconcile import checkout_mismatch_reason
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

logger = logging.getLogger(__name__)

STRIPE_CREATE_RETRY_WINDOW = timedelta(hours=23)
STRIPE_FIRST_DISPATCH_LEAD_SECONDS = 30 * 60 + 15
CHECKOUT_SAVE_SECONDS = 2.0


def _creation_window_open(now: datetime, reserved_at: datetime, expires_at: int, lead_seconds: int) -> bool:
    return (
        now.timestamp() + lead_seconds < expires_at
        and now - reserved_at < STRIPE_CREATE_RETRY_WINDOW
    )


def checkout_result(order: OrderModel) -> CheckoutResultDTO:
    payment = order.payment
    checkout_open = (
        order.status == OrderStatusENUM.PENDING
        and payment.status == PaymentStatusENUM.PENDING
        and payment.transaction_id is not None
        and payment.stripe_checkout_expired is None
        and (
            payment.stripe_checkout_expires_at is None  # Linked legacy sessions lack a saved deadline.
            or datetime.now(timezone.utc) < payment.stripe_checkout_expires_at
        )
    )
    return CheckoutResultDTO(
        order_id=order.id,
        payment_id=payment.id,
        stripe_checkout_url=payment.stripe_checkout_url if checkout_open else None,
        order_status=order.status,
        payment_status=payment.status,
    )


class CreateOrderCheckout:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        order_repository: OrderSQLAlchemyRepository,
        book_repository: BookSQLAlchemyREPO,
        stripe_checkout: StripeCheckoutGateway,
    ):
        self._transaction = transaction
        self._orders = order_repository
        self._books = book_repository
        self._stripe = stripe_checkout

    async def create(self, order_id: int) -> CheckoutResultDTO | None:
        async with self._transaction.root():
            order = await self._orders.get_by_id_with_items(order_id, for_update=True, load_books=False)
            if order is None or order.payment is None:
                return None

            payment = order.payment
            request = payment.stripe_checkout_request
            if not self._needs_session(order) or request is None:
                return checkout_result(order)

            now = await self._orders.session.scalar(select(func.clock_timestamp()))
            expires_at = request["expires_at"]
            previous_start = payment.stripe_checkout_started_at
            first_dispatch = payment.stripe_checkout_attempt_id is not None and previous_start is None
            # A replay can still retrieve Stripe's cached result after the creation window closes.
            lead_seconds = STRIPE_FIRST_DISPATCH_LEAD_SECONDS if first_dispatch else 0
            can_dispatch = (
                payment.stripe_checkout_rejected_at is None
                and _creation_window_open(now, order.created_at, expires_at, lead_seconds)
            )
            if can_dispatch:
                # A concurrent dispatch invalidates the first request's authority to release stock.
                dispatch = max(now, previous_start + timedelta(microseconds=1)) if previous_start else now
                payment.stripe_checkout_started_at = dispatch
            pending = checkout_result(order)

        if not can_dispatch:
            return await self._save(pending)

        rejected = False
        uncertainty = "missing_stripe_result"
        try:
            created = await self._stripe.create(pending.payment_id, request)
        except StripeCheckoutRejected:
            created = None
            rejected = first_dispatch
            uncertainty = "retry_rejected"

        if created is None and not rejected:
            log_order_event(
                logger, "checkout_create", outcome="uncertain", reason=uncertainty,
                order_id=pending.order_id, payment_id=pending.payment_id, level=logging.WARNING,
            )
            log_order_metric(logger, "checkout_uncertain_total", 1, source="checkout_create", reason=uncertainty)
            return pending
        return await self._save(pending, created=created, rejected_dispatch=dispatch if rejected else None)

    async def _save(
        self,
        pending: CheckoutResultDTO,
        *,
        created: StripeCheckout | None = None,
        rejected_dispatch: datetime | None = None,
    ) -> CheckoutResultDTO:
        try:
            async with asyncio.timeout(CHECKOUT_SAVE_SECONDS):
                if created is not None or rejected_dispatch is not None:
                    result = await self._finish(pending, created, rejected_dispatch)
                    if rejected_dispatch is None:
                        return result
                return await self._release_if_unpayable(pending)
        except (DBAPIError, TimeoutError) as exc:
            reason, sqlstate = classify_db_error(exc) if isinstance(exc, DBAPIError) else ("save_timeout", None)
            log_order_event(
                logger, "checkout_create", outcome="save_failed", reason=reason, sqlstate=sqlstate,
                order_id=pending.order_id, payment_id=pending.payment_id, level=logging.WARNING,
            )
            log_order_metric(logger, "checkout_uncertain_total", 1, source="checkout_save", reason=reason)
            return pending

    async def _finish(
        self,
        pending: CheckoutResultDTO,
        created: StripeCheckout | None,
        rejected_dispatch: datetime | None,
    ) -> CheckoutResultDTO:
        reason = None
        outcome = "unchanged"
        async with self._transaction.root():
            order = await self._orders.get_by_id_with_items(pending.order_id, for_update=True, load_books=False)
            if order is None or order.payment is None:
                return pending
            if not self._needs_session(order):
                return checkout_result(order)

            payment = order.payment
            if created is not None:
                reason = checkout_mismatch_reason(order, created, allow_legacy_discovery=True)
                if reason is None:
                    reason = await self._orders.get_stripe_binding_conflict(
                        payment.id, created.session_id, created.payment_intent_id,
                    )
                if reason is None:
                    expires_at = created.expires_at or datetime.fromtimestamp(
                        payment.stripe_checkout_request["expires_at"], tz=timezone.utc,
                    )
                    payment.transaction_id = created.session_id
                    payment.stripe_checkout_request = None
                    payment.stripe_checkout_expires_at = expires_at
                    if created.status == "complete":
                        payment.stripe_checkout_expired = False
                    if (
                        created.status == "open"
                        and created.payment_status == "unpaid"
                        and datetime.now(timezone.utc) < expires_at
                    ):
                        payment.stripe_checkout_url = created.url
                    outcome = "session_bound"
                else:
                    outcome = "conflict"
            elif rejected_dispatch is not None and payment.stripe_checkout_started_at == rejected_dispatch:
                payment.stripe_checkout_rejected_at = datetime.now(timezone.utc)
                outcome = "rejected"

            result = checkout_result(order)

        log_order_event(
            logger, "checkout_create", outcome=outcome, reason=reason,
            order_id=pending.order_id, payment_id=pending.payment_id,
            level=logging.WARNING if reason else logging.INFO,
        )
        if reason is not None:
            log_order_metric(logger, "checkout_uncertain_total", 1, source="checkout_create", reason=reason)
            log_order_metric(logger, "checkout_conflicts_total", 1, transition="checkout_create", reason=reason)
        return result

    async def _release_if_unpayable(self, pending: CheckoutResultDTO) -> CheckoutResultDTO:
        release_reason = None
        async with self._transaction.root():
            order = await self._orders.get_by_id_with_items(pending.order_id, for_update=True, load_books=False)
            if order is None or order.payment is None:
                return pending
            payment = order.payment
            request = payment.stripe_checkout_request
            if self._needs_session(order):
                if payment.stripe_checkout_rejected_at is not None:
                    release_reason = "stripe_rejected"
                elif (
                    request is not None
                    and payment.stripe_checkout_attempt_id is not None
                    and payment.stripe_checkout_started_at is None
                ):
                    now = await self._orders.session.scalar(select(func.clock_timestamp()))
                    if not _creation_window_open(
                        now, order.created_at, request["expires_at"], STRIPE_FIRST_DISPATCH_LEAD_SECONDS,
                    ):
                        release_reason = "creation_window_closed"
                if release_reason is not None:
                    await cancel_checkout_reservation(order, self._books)

            result = checkout_result(order)

        if release_reason is not None:
            log_order_event(
                logger, "release_reservation", outcome="released", reason=release_reason,
                order_id=pending.order_id, payment_id=pending.payment_id,
            )
        return result

    @staticmethod
    def _needs_session(order: OrderModel) -> bool:
        return (
            order.status == OrderStatusENUM.PENDING
            and order.payment.status == PaymentStatusENUM.PENDING
            and order.payment.transaction_id is None
        )
