import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from time import monotonic

import httpx
import stripe

from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.observability import log_order_event, log_order_metric

logger = logging.getLogger(__name__)

STRIPE_WAIT_SECONDS = 6.0
STRIPE_CONCURRENCY = 8


class StripeCheckoutRejected(Exception):
    """Stripe explicitly rejected the checkout creation request."""


def _is_definite_rejection(exc: stripe.StripeError) -> bool:
    retry_requested = any(
        name.lower() == "stripe-should-retry" and value.lower() == "true"
        for name, value in (exc.headers or {}).items()
    )
    return (
        not retry_requested
        and exc.http_status in {400, 401, 402, 403, 404}
        and isinstance(exc, (
            stripe.InvalidRequestError,
            stripe.AuthenticationError,
            stripe.CardError,
            stripe.PermissionError,
        ))
    )


class StripeCheckoutGateway:
    def __init__(self, secret_key: str):
        self._transport = stripe.HTTPXClient(timeout=httpx.Timeout(4, connect=2))
        client = stripe.StripeClient(secret_key, http_client=self._transport, max_network_retries=0)
        self._sessions = client.v1.checkout.sessions
        self._slots = asyncio.Semaphore(STRIPE_CONCURRENCY)

    async def close(self) -> None:
        await self._transport.close_async()

    @asynccontextmanager
    async def _network_budget(self, operation: str):
        started = monotonic()
        outcome = "interrupted"
        try:
            async with asyncio.timeout(STRIPE_WAIT_SECONDS), self._slots:
                yield
            outcome = "ok"
        except TimeoutError:
            outcome = "timeout"
            raise
        except stripe.StripeError as exc:
            outcome = "rejected" if operation == "create" and _is_definite_rejection(exc) else "stripe_error"
            raise
        finally:
            log_order_metric(
                logger, "stripe_request_duration_seconds", monotonic() - started,
                operation=operation, outcome=outcome,
            )

    async def create(self, payment_id: int, request: dict) -> StripeCheckout | None:
        attempt = request["metadata"].get("checkout_attempt_id", payment_id)
        try:
            async with self._network_budget("create"):
                session = await self._sessions.create_async(
                    request,
                    options={"idempotency_key": f"bookshop_checkout_{attempt}"},
                )
        except (stripe.StripeError, TimeoutError) as exc:
            rejected = isinstance(exc, stripe.StripeError) and _is_definite_rejection(exc)
            log_order_event(
                logger, "stripe_checkout_request", outcome="rejected" if rejected else "uncertain",
                payment_id=payment_id, reason=type(exc).__name__, level=logging.WARNING,
            )
            if rejected:
                raise StripeCheckoutRejected from None
            return None

        checkout = StripeCheckout.from_payload(session.to_dict())
        if checkout is None:
            log_order_event(
                logger, "stripe_checkout_request", outcome="uncertain", payment_id=payment_id,
                reason="invalid_stripe_response", level=logging.WARNING,
            )
        return checkout

    async def retrieve(self, session_id: str) -> StripeCheckout | None:
        async with self._network_budget("retrieve"):
            session = await self._sessions.retrieve_async(
                session_id,
                {"expand": ["payment_intent.latest_charge"]},
            )
        return StripeCheckout.from_payload(session.to_dict())

    async def find_session_id(
        self,
        *,
        order_id: int,
        payment_id: int,
        created_at: datetime,
        checkout_expires_at: int | None,
        attempt_id: str | None,
    ) -> str | None:
        # A lost create response has no Stripe ID locally. Stripe's list API can
        # filter by creation time. Match the metadata before retrieving a session.
        created = {
            "gte": int((created_at - timedelta(minutes=1)).timestamp()),
            "lte": checkout_expires_at or int((created_at + timedelta(hours=1)).timestamp()),
        }
        async with self._network_budget("list"):
            sessions = await self._sessions.list_async({"created": created, "limit": 100})
            matching_id = None
            async for session in sessions.auto_paging_iter():
                checkout = StripeCheckout.from_payload(session.to_dict())
                if checkout is None or (
                    checkout.order_id, checkout.payment_id, checkout.attempt_id,
                ) != (order_id, payment_id, attempt_id):
                    continue
                if matching_id is not None:
                    return None
                matching_id = checkout.session_id
        return matching_id
