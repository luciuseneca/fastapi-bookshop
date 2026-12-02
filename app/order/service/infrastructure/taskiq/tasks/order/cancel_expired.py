import asyncio
import logging
from datetime import datetime, timedelta, timezone
from random import uniform
from uuid import UUID, uuid4

import stripe
from dishka import AsyncContainer, Scope
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as DatabasePoolTimeout

from app.core.db.postgres import DatabaseHelper
from app.order.db.errors import classify_db_error
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.stripe_checkout import CheckoutReconciliationCandidate
from app.order.observability import log_order_event, log_order_metric
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.shared.service.infrastructure.taskiq.broker import taskiq_broker

logger = logging.getLogger(__name__)

RECONCILIATION_BUDGET_SECONDS = 120
RECONCILIATION_BATCH_SIZE = 8
RECONCILIATION_LEASE = timedelta(minutes=3)
RECONCILIATION_ATTEMPT_SECONDS = 20
RECONCILIATION_DB_SECONDS = 3


def _failure(exc: Exception) -> tuple[str, str | None]:
    if isinstance(exc, DBAPIError):
        return classify_db_error(exc)
    if isinstance(exc, DatabasePoolTimeout):
        return "database_pool_timeout", None
    if isinstance(exc, TimeoutError):
        return "operation_timeout", None
    if isinstance(exc, stripe.APIConnectionError):
        return "stripe_connection_failure", None
    if isinstance(exc, stripe.RateLimitError):
        return "stripe_rate_limit", None
    if isinstance(exc, stripe.InvalidRequestError):
        return "stripe_invalid_request", None
    if isinstance(exc, (stripe.AuthenticationError, stripe.PermissionError)):
        return "stripe_access_denied", None
    if isinstance(exc, stripe.StripeError):
        return "stripe_error", None
    return "unexpected_error", None


def _retry_after(attempts: int) -> timedelta:
    base_seconds = min(150 * 2 ** min(attempts - 1, 4), 30 * 60)
    return timedelta(seconds=base_seconds * uniform(0.8, 1.0))


@taskiq_broker.task(
    task_name="retry_pending_order_checkouts",
    schedule=[{"cron": "* * * * *"}],
)
async def retry_pending_order_checkouts() -> None:
    from app.core.container import create_dishka_container
    from app.order.usecase.order.create_checkout import CreateOrderCheckout

    now = datetime.now(tz=timezone.utc)
    container = create_dishka_container()
    database = await container.get(DatabaseHelper)
    try:
        after_id = 0
        while True:
            async with database.session_factory() as session:
                order_ids = await OrderSQLAlchemyRepository(session).get_checkout_retry_ids(now, after_id)
            if not order_ids:
                break

            after_id = order_ids[-1]
            for order_id in order_ids:
                try:
                    async with container(scope=Scope.REQUEST) as request_container:
                        checkout = await request_container.get(CreateOrderCheckout)
                        await checkout.create(order_id)
                except Exception as exc:
                    reason, sqlstate = _failure(exc)
                    log_order_event(
                        logger, "checkout_retry", order_id=order_id, outcome="retry_pending",
                        reason=reason, sqlstate=sqlstate, level=logging.WARNING,
                    )
    finally:
        try:
            await container.close()
        finally:
            await database.dispose()


@taskiq_broker.task(
    task_name="cancel_expired_pending_orders",
    schedule=[{"cron": "*/10 * * * *"}],
)
async def cancel_expired_pending_orders() -> None:
    # Import after registering the broker and its tasks.
    from app.core.container import create_dishka_container

    container = create_dishka_container()
    database = await container.get(DatabaseHelper)
    try:
        stripe_checkout = await container.get(StripeCheckoutGateway)
        try:
            async with asyncio.timeout(RECONCILIATION_BUDGET_SECONDS):
                await _report_backlog_age(database)
                while True:
                    token = uuid4()
                    try:
                        async with asyncio.timeout(RECONCILIATION_DB_SECONDS):
                            async with database.session_factory() as session, session.begin():
                                candidates = await OrderSQLAlchemyRepository(session).claim_checkout_reconciliation_batch(
                                    token=token, lease=RECONCILIATION_LEASE, limit=RECONCILIATION_BATCH_SIZE,
                                )
                    except (DBAPIError, DatabasePoolTimeout, TimeoutError) as exc:
                        reason, sqlstate = _failure(exc)
                        log_order_event(
                            logger, "reconciliation_claim", outcome="failed", reason=reason,
                            sqlstate=sqlstate, level=logging.WARNING,
                        )
                        break
                    if not candidates:
                        break

                    # The claim has committed and all order locks have been released.
                    async with asyncio.TaskGroup() as work:
                        for candidate in candidates:
                            work.create_task(_process_candidate(container, database, stripe_checkout, candidate, token))
        except TimeoutError:
            # A canceled worker leaves a bounded lease for any incomplete item.
            log_order_event(logger, "reconciliation", outcome="budget_exhausted")
    finally:
        try:
            await container.close()
        finally:
            await database.dispose()


async def _report_backlog_age(database: DatabaseHelper) -> None:
    try:
        async with asyncio.timeout(RECONCILIATION_DB_SECONDS), database.session_factory() as session:
            async with session.begin():
                age = await OrderSQLAlchemyRepository(session).oldest_unreconciled_checkout_age()
    except (DBAPIError, DatabasePoolTimeout, TimeoutError) as exc:
        reason, sqlstate = _failure(exc)
        log_order_event(
            logger, "reconciliation_backlog", outcome="failed", reason=reason,
            sqlstate=sqlstate, level=logging.WARNING,
        )
    else:
        log_order_metric(logger, "oldest_unreconciled_payment_age_seconds", age)


async def _process_candidate(
    container: AsyncContainer,
    database: DatabaseHelper,
    stripe_checkout: StripeCheckoutGateway,
    candidate: CheckoutReconciliationCandidate,
    token: UUID,
) -> None:
    order_id, payment_id = candidate.order_id, candidate.payment_id
    sqlstate = None
    try:
        async with asyncio.timeout(RECONCILIATION_ATTEMPT_SECONDS):
            outcome, reason = await _reconcile_candidate(container, stripe_checkout, candidate, token)
    except Exception as exc:
        outcome = "retry_pending"
        reason, sqlstate = _failure(exc)

    attempts = min(candidate.reconciliation_attempts + 1, 16) if reason else 0
    try:
        async with asyncio.timeout(RECONCILIATION_DB_SECONDS):
            async with database.session_factory() as session, session.begin():
                retry_scheduled = await OrderSQLAlchemyRepository(session).finish_checkout_reconciliation(
                    payment_id=payment_id, token=token, attempts=attempts,
                    retry_after=_retry_after(attempts) if reason else None,
                )
    except (DBAPIError, DatabasePoolTimeout, TimeoutError) as exc:
        finish_reason, finish_sqlstate = _failure(exc)
        log_order_event(
            logger, "reconciliation_finish", order_id=order_id, payment_id=payment_id,
            outcome="failed", reason=finish_reason, sqlstate=finish_sqlstate, level=logging.WARNING,
        )
        retry_scheduled = None

    if reason == "reconciliation_unchanged" and retry_scheduled is False:
        outcome, reason = "unchanged", None
    if reason and reason != "checkout_open":
        log_order_metric(logger, "checkout_uncertain_total", 1, source="worker", reason=reason)
    log_order_event(
        logger, "reconciliation", order_id=order_id, payment_id=payment_id, outcome=outcome,
        reason=reason, sqlstate=sqlstate,
        level=logging.WARNING if reason and reason != "checkout_open" else logging.INFO,
    )


async def _reconcile_candidate(
    container: AsyncContainer,
    stripe_checkout: StripeCheckoutGateway,
    candidate: CheckoutReconciliationCandidate,
    token: UUID,
) -> tuple[str, str | None]:
    from app.order.usecase.order.reconcile import ReconcileOrderCheckout, ReconciliationOutcome

    session_id = candidate.session_id or await stripe_checkout.find_session_id(
        order_id=candidate.order_id,
        payment_id=candidate.payment_id,
        created_at=candidate.created_at,
        checkout_expires_at=candidate.checkout_expires_at,
        attempt_id=candidate.attempt_id,
    )
    if session_id is None:
        return "retry_pending", "stripe_session_missing"

    checkout = await stripe_checkout.retrieve(session_id)
    if checkout is None or (checkout.order_id, checkout.payment_id, checkout.session_id) != (
        candidate.order_id, candidate.payment_id, session_id,
    ):
        return "retry_pending", "stripe_session_unverified"

    async with container(scope=Scope.REQUEST) as request_container:
        reconciliation = await request_container.get(ReconcileOrderCheckout)
        outcome = await reconciliation.apply(
            checkout, allow_legacy_discovery=candidate.session_id is None, claim_token=token,
        )
    if outcome is ReconciliationOutcome.UNCHANGED:
        return "retry_pending", "checkout_open" if checkout.status == "open" else "reconciliation_unchanged"
    return outcome.value, None
