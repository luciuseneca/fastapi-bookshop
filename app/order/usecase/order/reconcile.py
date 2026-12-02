import logging
from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID

from sqlalchemy.exc import DBAPIError

from app.order.db.errors import classify_db_error
from app.order.db.models.order import OrderModel, OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import StripeCheckout, StripeCheckoutWebhook
from app.order.dto.order.stripe_post_payment import StripePostPaymentWebhook
from app.order.observability import log_order_event, log_order_metric
from app.order.usecase.order.checkout_stock import cancel_checkout_reservation, lock_order_books
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction
from app.shared.pricing import to_minor_units
from app.user.db.postgres.models import CUSTOMER_EVENT_WEIGHTS, CustomerEventENUM, CustomerEventModel
from app.user.db.postgres.repositories.sqlalchemy.customer_event import CustomerEventSQLAlchemyREPO
from app.user.services.infrastructure.customer.reco_profile_refresh import CustomerRecoProfileRefresh

logger = logging.getLogger(__name__)

PAYMENT_CONFLICTS = frozenset({
    "amount_mismatch", "currency_mismatch", "session_state_mismatch", "order_state_mismatch",
    "session_mismatch", "session_already_linked", "payment_intent_already_linked", "attempt_mismatch",
    "payment_mismatch", "mode_mismatch",
})


class ReconciliationOutcome(StrEnum):
    UNCHANGED = "unchanged"
    PAID = "paid"
    CANCELED = "canceled"
    REFUND_REQUIRED = "refund_required"


def checkout_mismatch_reason(
    order: OrderModel, checkout: StripeCheckout, *, allow_legacy_discovery: bool = False,
) -> str | None:
    if order.id != checkout.order_id:
        return "order_mismatch"
    payment = order.payment
    if payment is None or payment.id != checkout.payment_id:
        return "payment_mismatch"
    if checkout.mode != "payment":
        return "mode_mismatch"
    if payment.transaction_id not in (None, checkout.session_id):
        return "session_mismatch"
    if checkout.attempt_id != payment.stripe_checkout_attempt_id:
        return "attempt_mismatch"
    if payment.transaction_id is None and payment.stripe_checkout_attempt_id is None:
        # A legacy attempt lacks a nonce. Only a Stripe API lookup can bind its unknown session.
        request = payment.stripe_checkout_request or {}
        if not allow_legacy_discovery or request.get("metadata") != {
            "order_id": str(order.id), "payment_id": str(payment.id),
        }:
            return "unbound_legacy_session"
    if checkout.currency != (payment.currency or "USD"):
        return "currency_mismatch"
    if checkout.amount_total != to_minor_units(payment.amount):
        return "amount_mismatch"
    return None


class ReconcileOrderCheckout:
    def __init__(
        self,
        transaction: SQLAlchemyTransaction,
        order_repository: OrderSQLAlchemyRepository,
        book_repository: BookSQLAlchemyREPO,
        cart_repository: CartSQLAlchemyRepository,
        event_repository: CustomerEventSQLAlchemyREPO,
        profile_refresh: CustomerRecoProfileRefresh,
    ):
        self._transaction = transaction
        self._order_repository = order_repository
        self._book_repository = book_repository
        self._cart_repository = cart_repository
        self._event_repository = event_repository
        self._profile_refresh = profile_refresh

    async def apply(
        self, checkout: StripeCheckout, *, allow_legacy_discovery: bool = False, claim_token: UUID | None = None,
    ) -> ReconciliationOutcome:
        return await self._process(
            checkout, allow_legacy_discovery=allow_legacy_discovery, claim_token=claim_token,
        )

    async def process_webhook(self, webhook: StripeCheckoutWebhook) -> ReconciliationOutcome:
        self._observe_webhook_delay(webhook.event_type, webhook.event_at)
        try:
            return await self._process(webhook.checkout, webhook=webhook)
        except DBAPIError as exc:
            self._log_webhook_db_failure(webhook.event_type, webhook.event_id, exc)
            raise

    async def process_post_payment(self, webhook: StripePostPaymentWebhook) -> None:
        self._observe_webhook_delay(webhook.event_type, webhook.event_at)
        order_id, payment_id = None, None
        try:
            async with self._transaction.root():
                entry = await self._order_repository.claim_stripe_event(
                    webhook.event_id, webhook.event_type, None,
                )
                if entry is None:
                    outcome = "duplicate"
                elif webhook.review is None:
                    outcome = entry.outcome = "invalid_payment_review"
                else:
                    order_id, payment_id = await self._order_repository.record_stripe_payment_review(
                        webhook.event_id, webhook.event_type, webhook.review,
                    )
                    outcome = entry.outcome = "operator_review"
        except DBAPIError as exc:
            self._log_webhook_db_failure(webhook.event_type, webhook.event_id, exc)
            raise

        log_order_event(
            logger, webhook.event_type, outcome=outcome, event_id=webhook.event_id,
            order_id=order_id, payment_id=payment_id,
        )

    @staticmethod
    def _observe_webhook_delay(event_type: str, event_at: datetime | None) -> None:
        if event_at is not None:
            delay = max(0.0, (datetime.now(timezone.utc) - event_at).total_seconds())
            log_order_metric(logger, "stripe_webhook_delay_seconds", delay, event_type=event_type)

    @staticmethod
    def _log_webhook_db_failure(event_type: str, event_id: str, exc: DBAPIError) -> None:
        reason, sqlstate = classify_db_error(exc)
        log_order_event(
            logger, event_type, outcome="database_failure", event_id=event_id,
            reason=reason, sqlstate=sqlstate, level=logging.WARNING,
        )

    async def _process(
        self,
        checkout: StripeCheckout | None,
        *,
        allow_legacy_discovery: bool = False,
        webhook: StripeCheckoutWebhook | None = None,
        claim_token: UUID | None = None,
    ) -> ReconciliationOutcome:
        entry = None
        reason = None
        user_id = None
        outcome = ReconciliationOutcome.UNCHANGED
        transition = webhook.event_type if webhook else "checkout_reconcile"
        event_id = webhook.event_id if webhook else None
        async with self._transaction.root():
            if webhook is not None:
                # The receipt and any business changes commit together. A delivery can be retried after rollback.
                entry = await self._order_repository.claim_stripe_event(
                    webhook.event_id, webhook.event_type, webhook.session_id,
                )
                if entry is None:
                    log_order_event(logger, transition, outcome="duplicate", event_id=event_id)
                    return ReconciliationOutcome.UNCHANGED
                reason = webhook.rejection_reason

            if checkout is not None:
                order = await self._order_repository.get_by_id_with_items(
                    checkout.order_id, for_update=True, load_books=checkout.succeeded,
                )
                if order is None:
                    reason = "unknown_order"
                elif claim_token is not None and (
                    order.payment is None
                    or not await self._order_repository.checkout_reconciliation_claim_active(
                        order.payment.id, claim_token,
                    )
                ):
                    reason = "stale_claim"
                else:
                    reason = checkout_mismatch_reason(
                        order, checkout, allow_legacy_discovery=allow_legacy_discovery,
                    )
                    if reason is None:
                        reason = await self._order_repository.get_stripe_binding_conflict(
                            order.payment.id, checkout.session_id, checkout.payment_intent_id,
                        )
                    if reason is None:
                        user_id = order.user_id
                        if checkout.expires_at is not None:
                            order.payment.stripe_checkout_expires_at = checkout.expires_at
                        failed = webhook is not None and webhook.event_type == "checkout.session.async_payment_failed"
                        if (checkout.expired or failed) and order.payment.status == PaymentStatusENUM.SUCCESS:
                            reason = "order_state_mismatch"
                        else:
                            outcome = await self._transition(order, checkout, failed=failed)

            if entry is not None:
                entry.outcome = reason or outcome.value

        order_id = checkout.order_id if checkout else None
        payment_id = checkout.payment_id if checkout else None
        log_order_event(
            logger, transition, outcome=outcome, order_id=order_id, payment_id=payment_id,
            event_id=event_id, reason=reason, level=logging.WARNING if reason else logging.INFO,
        )
        if reason in PAYMENT_CONFLICTS:
            log_order_metric(logger, "checkout_conflicts_total", 1, transition=transition, reason=reason)
        if outcome == ReconciliationOutcome.CANCELED:
            log_order_event(
                logger, "release_reservation", outcome="released", order_id=order_id,
                payment_id=payment_id, event_id=event_id,
            )
        if outcome == ReconciliationOutcome.PAID and user_id is not None:
            await self._profile_refresh.after_events_saved(user_id)
        elif outcome == ReconciliationOutcome.REFUND_REQUIRED:
            log_order_event(
                logger, "late_payment", outcome=outcome, order_id=order_id,
                payment_id=payment_id, event_id=event_id, level=logging.WARNING,
            )
        return outcome

    async def _transition(
        self, order: OrderModel, checkout: StripeCheckout, *, failed: bool,
    ) -> ReconciliationOutcome:
        payment = order.payment
        if payment.status == PaymentStatusENUM.SUCCESS:
            return ReconciliationOutcome.UNCHANGED
        if order.status != OrderStatusENUM.PENDING and not (
            checkout.succeeded and order.status == OrderStatusENUM.CANCELED
        ):
            return ReconciliationOutcome.UNCHANGED

        if not (checkout.succeeded or checkout.expired or failed):
            if checkout.status == "open" and checkout.payment_status == "unpaid" and checkout.url:
                payment.transaction_id = checkout.session_id
                payment.stripe_checkout_request = None
                payment.stripe_checkout_url = checkout.url
            return ReconciliationOutcome.UNCHANGED

        # A signed notification may arrive before checkout creation saves the session ID.
        payment.transaction_id = checkout.session_id
        payment.currency = checkout.currency
        payment.stripe_checkout_request = None
        payment.stripe_checkout_url = None
        if checkout.expired or failed:
            await cancel_checkout_reservation(order, self._book_repository)
            return ReconciliationOutcome.CANCELED
        return await self._confirm(order, checkout)

    async def _confirm(self, order: OrderModel, checkout: StripeCheckout) -> ReconciliationOutcome:
        payment = order.payment
        payment.status = PaymentStatusENUM.SUCCESS
        payment.payment_intent_id = checkout.payment_intent_id
        payment.paid_at = checkout.paid_at or datetime.now(timezone.utc)

        if order.status == OrderStatusENUM.CANCELED:
            quantities, books = await lock_order_books(order, self._book_repository)
            if len(books) != len(quantities) or any(
                not book.is_available or book.quantity < quantities[book.id] for book in books.values()
            ):
                order.status = OrderStatusENUM.REFUND_REQUIRED
                return ReconciliationOutcome.REFUND_REQUIRED

            for book_id, quantity in quantities.items():
                books[book_id].quantity -= quantity

        order.status = OrderStatusENUM.PAID
        self._event_repository.add_many([
            CustomerEventModel(
                user_id=order.user_id,
                book_id=item.book_id,
                event_type=CustomerEventENUM.PURCHASE,
                metada={"order_item_id": item.id},
                category_id=item.book.category_id,
                author_id=item.book.author_id,
                weight=CUSTOMER_EVENT_WEIGHTS[CustomerEventENUM.PURCHASE],
                created_at=payment.paid_at,
            )
            for item in order.items
        ])
        await self._cart_repository.remove_items_by_customer_and_books(
            user_id=order.user_id,
            book_ids=[item.book_id for item in order.items],
        )
        return ReconciliationOutcome.PAID
