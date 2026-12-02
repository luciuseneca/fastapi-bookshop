from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Self


STRIPE_CHECKOUT_EVENT_TYPES = frozenset({
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
})


def _stripe_identifier(value: object) -> str | None:
    if isinstance(value, str) and 1 <= len(value) <= 255 and value.isascii() and value.isprintable():
        return value
    return None


def _local_id(value: object) -> int | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 10 or not value.isascii() or not value.isdecimal():
        return None
    result = int(value)
    return result if 1 <= result <= 2_147_483_647 else None


def _stripe_timestamp(value: object) -> datetime | None:
    if type(value) is not int or value < 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class CheckoutReconciliationCandidate:
    order_id: int
    payment_id: int
    session_id: str | None
    created_at: datetime
    checkout_expires_at: int | None
    attempt_id: str | None = None
    reconciliation_attempts: int = 0


@dataclass(frozen=True, slots=True)
class StripeCheckout:
    session_id: str
    order_id: int
    payment_id: int
    status: str | None
    payment_status: str | None
    amount_total: int | None
    currency: str | None
    payment_intent_id: str | None = None
    paid_at: datetime | None = None
    attempt_id: str | None = None
    mode: str = "payment"
    url: str | None = None
    expires_at: datetime | None = None

    @classmethod
    def from_payload(cls, data: Mapping[str, object], *, paid_at: datetime | None = None) -> Self | None:
        checkout, _ = cls._parse(data, paid_at=paid_at)
        return checkout

    @classmethod
    def _parse(
        cls, data: Mapping[str, object], *, paid_at: datetime | None,
    ) -> tuple[Self, None] | tuple[None, str]:
        session_id = _stripe_identifier(data.get("id"))
        if data.get("object") != "checkout.session" or session_id is None:
            return None, "invalid_checkout_session"
        if data.get("mode") != "payment":
            return None, "mode_mismatch"

        metadata = data.get("metadata")
        if not isinstance(metadata, Mapping):
            return None, "invalid_order_metadata"
        order_id = _local_id(metadata.get("order_id"))
        payment_id = _local_id(metadata.get("payment_id"))
        if order_id is None or payment_id is None:
            return None, "invalid_order_metadata"
        attempt = metadata.get("checkout_attempt_id")
        attempt_id = _stripe_identifier(attempt)
        if attempt is not None and (attempt_id is None or len(attempt_id) > 36):
            return None, "invalid_checkout_attempt"

        amount = data.get("amount_total")
        if type(amount) is not int or amount < 0:
            return None, "invalid_checkout_amount"
        currency = data.get("currency")
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            return None, "invalid_checkout_currency"

        intent = data.get("payment_intent")
        if isinstance(intent, Mapping):
            charge = intent.get("latest_charge")
            if paid_at is None and isinstance(charge, Mapping):
                paid_at = _stripe_timestamp(charge.get("created"))
            intent = intent.get("id")
        payment_intent_id = _stripe_identifier(intent)
        if intent is not None and payment_intent_id is None:
            return None, "invalid_payment_intent"

        status = data.get("status")
        payment_status = data.get("payment_status")
        url = data.get("url")
        expires_at = _stripe_timestamp(data.get("expires_at"))
        if data.get("expires_at") is not None and expires_at is None:
            return None, "invalid_checkout_expiration"
        return cls(
            session_id=session_id,
            order_id=order_id,
            payment_id=payment_id,
            status=status if isinstance(status, str) else None,
            payment_status=payment_status if isinstance(payment_status, str) else None,
            amount_total=amount,
            currency=currency.upper(),
            payment_intent_id=payment_intent_id,
            paid_at=paid_at,
            attempt_id=attempt_id,
            url=url if isinstance(url, str) else None,
            expires_at=expires_at,
        ), None

    @property
    def succeeded(self) -> bool:
        return self.status == "complete" and (
            self.payment_status == "paid"
            or (self.payment_status == "no_payment_required" and self.amount_total == 0)
        )

    @property
    def expired(self) -> bool:
        return self.status == "expired" and self.payment_status == "unpaid"


@dataclass(frozen=True, slots=True)
class StripeCheckoutWebhook:
    event_id: str
    event_type: str
    session_id: str | None
    checkout: StripeCheckout | None = None
    rejection_reason: str | None = None
    event_at: datetime | None = None

    @classmethod
    def from_payload(cls, event: Mapping[str, object]) -> Self | None:
        event_type = event.get("type")
        if not isinstance(event_type, str) or event_type not in STRIPE_CHECKOUT_EVENT_TYPES:
            return None
        event_id = _stripe_identifier(event.get("id"))
        if event_id is None:
            raise ValueError("invalid Stripe event ID")

        event_time = _stripe_timestamp(event.get("created"))
        data = event.get("data")
        session = data.get("object") if isinstance(data, Mapping) else None
        if not isinstance(session, Mapping):
            return cls(event_id, event_type, None, rejection_reason="invalid_checkout_session", event_at=event_time)
        session_id = _stripe_identifier(session.get("id"))

        if event_time is None:
            return cls(event_id, event_type, session_id, rejection_reason="invalid_event_time")
        checkout, reason = StripeCheckout._parse(session, paid_at=event_time)
        if checkout is None:
            return cls(event_id, event_type, session_id, rejection_reason=reason, event_at=event_time)
        if not cls._matches_event_type(event_type, checkout):
            return cls(
                event_id, event_type, session_id, rejection_reason="session_state_mismatch", event_at=event_time,
            )
        return cls(event_id, event_type, session_id, checkout, event_at=event_time)

    @staticmethod
    def _matches_event_type(event_type: str, checkout: StripeCheckout) -> bool:
        if event_type == "checkout.session.expired":
            return checkout.expired
        if event_type == "checkout.session.async_payment_succeeded":
            return checkout.succeeded
        if event_type == "checkout.session.async_payment_failed":
            return checkout.status == "complete" and checkout.payment_status == "unpaid"
        return checkout.status == "complete" and (checkout.succeeded or checkout.payment_status == "unpaid")
