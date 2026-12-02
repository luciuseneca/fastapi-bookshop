import logging
from datetime import datetime, timedelta, timezone

from dishka import Scope

from app.core.config.base import get_settings
from app.core.db.postgres import DatabaseHelper
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.service.infrastructure.stripe_checkout import MIN_CHECKOUT_TTL_MINUTES, StripeCheckoutGateway
from app.shared.service.infrastructure.taskiq.broker import taskiq_broker

logger = logging.getLogger(__name__)

EXPIRE_BUFFER_MINUTES = 10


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
                    logger.warning("Stripe checkout will retry order %d (%s)", order_id, type(exc).__name__)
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
    from app.order.usecase.order.reconcile import ReconcileOrderCheckout

    now = datetime.now(tz=timezone.utc)
    ttl_minutes = max(MIN_CHECKOUT_TTL_MINUTES, get_settings().stripe.checkout_ttl_minutes) + EXPIRE_BUFFER_MINUTES
    cutoff = now - timedelta(minutes=ttl_minutes)

    container = create_dishka_container()
    database = await container.get(DatabaseHelper)
    try:
        stripe_checkout = await container.get(StripeCheckoutGateway)
        after_id = 0
        while True:
            async with database.session_factory() as session:
                candidates = await OrderSQLAlchemyRepository(session).get_checkout_reconciliation_candidates(
                    cutoff, after_id, unresolved_cutoff=now - timedelta(minutes=2),
                )
            if not candidates:
                break

            after_id = candidates[-1].order_id
            for candidate in candidates:
                try:
                    session_id = candidate.session_id or await stripe_checkout.find_session_id(
                        order_id=candidate.order_id,
                        payment_id=candidate.payment_id,
                        created_at=candidate.created_at,
                        checkout_expires_at=candidate.checkout_expires_at,
                        attempt_id=candidate.attempt_id,
                    )
                    if session_id is None:
                        logger.warning("Stripe checkout could not be located for order %d", candidate.order_id)
                        continue

                    checkout = await stripe_checkout.retrieve(session_id)
                    if checkout is None or (
                        checkout.order_id, checkout.payment_id, checkout.session_id,
                    ) != (candidate.order_id, candidate.payment_id, session_id):
                        logger.warning("Stripe checkout could not be verified for order %d", candidate.order_id)
                        continue

                    async with container(scope=Scope.REQUEST) as request_container:
                        reconciliation = await request_container.get(ReconcileOrderCheckout)
                        await reconciliation.apply(checkout, allow_legacy_discovery=candidate.session_id is None)
                except Exception as exc:
                    logger.warning(
                        "Stripe checkout reconciliation will retry order %d (%s)",
                        candidate.order_id,
                        type(exc).__name__,
                    )
    finally:
        try:
            await container.close()
        finally:
            await database.dispose()
