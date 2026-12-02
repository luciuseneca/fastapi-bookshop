import logging
from datetime import datetime, timedelta

import stripe

from app.order.dto.order.stripe_checkout import StripeCheckout

logger = logging.getLogger(__name__)


class StripeCheckoutGateway:
    def __init__(self, secret_key: str):
        self._secret_key = secret_key

    async def create(self, payment_id: int, request: dict) -> stripe.checkout.Session | None:
        try:
            return await stripe.checkout.Session.create_async(
                **request,
                api_key=self._secret_key,
                idempotency_key=f"bookshop_checkout_{payment_id}",
            )
        except stripe.StripeError as exc:
            # A timeout can follow creation. Keep the reservation until it can be reconciled.
            logger.warning("Stripe checkout creation for payment %d (%s)", payment_id, type(exc).__name__)
            return None

    async def retrieve(self, session_id: str) -> StripeCheckout | None:
        session = await stripe.checkout.Session.retrieve_async(
            session_id,
            api_key=self._secret_key,
            expand=["payment_intent.latest_charge"],
        )
        return StripeCheckout.from_payload(session.to_dict())

    async def find_session_id(
        self,
        *,
        order_id: int,
        payment_id: int,
        created_at: datetime,
        checkout_expires_at: int | None,
    ) -> str | None:
        # A lost create response has no Stripe ID locally. Stripe's list API can
        # filter by creation time; the two metadata IDs identify our checkout.
        created = {
            "gte": int((created_at - timedelta(minutes=1)).timestamp()),
            "lte": checkout_expires_at or int((created_at + timedelta(hours=1)).timestamp()),
        }
        sessions = await stripe.checkout.Session.list_async(
            api_key=self._secret_key,
            created=created,
            limit=100,
        )
        matching_id = None
        async for session in sessions.auto_paging_iter():
            checkout = StripeCheckout.from_payload(session.to_dict())
            if checkout is None or (checkout.order_id, checkout.payment_id) != (order_id, payment_id):
                continue
            if matching_id is not None:
                # Ambiguous provider results must never release the reservation.
                return None
            matching_id = checkout.session_id
        return matching_id
