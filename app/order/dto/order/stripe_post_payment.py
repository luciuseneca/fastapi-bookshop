from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Self

from app.order.dto.order.stripe_checkout import _stripe_identifier, _stripe_timestamp

REFUND_EVENTS = frozenset({"refund.created", "refund.updated", "refund.failed"})
DISPUTE_EVENTS = frozenset({
    "charge.dispute.created", "charge.dispute.updated", "charge.dispute.closed",
    "charge.dispute.funds_withdrawn", "charge.dispute.funds_reinstated",
})


def _expandable_id(value: object) -> str | None:
    return _stripe_identifier(value.get("id") if isinstance(value, Mapping) else value)


@dataclass(frozen=True, slots=True)
class StripePaymentReview:
    object_id: str
    payment_intent_id: str | None
    charge_id: str | None
    status: str
    amount_minor: int
    currency: str
    event_at: datetime


@dataclass(frozen=True, slots=True)
class StripePostPaymentWebhook:
    event_id: str
    event_type: str
    event_at: datetime | None
    review: StripePaymentReview | None

    @classmethod
    def from_payload(cls, event: Mapping[str, object]) -> Self | None:
        event_type = event.get("type")
        if not isinstance(event_type, str) or event_type not in REFUND_EVENTS | DISPUTE_EVENTS:
            return None
        event_id = _stripe_identifier(event.get("id"))
        if event_id is None:
            raise ValueError("invalid Stripe event ID")

        data = event.get("data")
        obj = data.get("object") if isinstance(data, Mapping) else None
        event_at = _stripe_timestamp(event.get("created"))
        kind = "refund" if event_type in REFUND_EVENTS else "dispute"
        review = cls._parse_review(obj, kind, event_at)
        return cls(event_id, event_type, event_at, review)

    @staticmethod
    def _parse_review(obj: object, kind: str, event_at: datetime | None) -> StripePaymentReview | None:
        if event_at is None or not isinstance(obj, Mapping) or obj.get("object") != kind:
            return None
        object_id = _stripe_identifier(obj.get("id"))
        status = _stripe_identifier(obj.get("status"))
        amount = obj.get("amount")
        currency = obj.get("currency")
        if object_id is None or status is None or len(status) > 80:
            return None
        if type(amount) is not int or not 0 <= amount < 2**63:
            return None
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            return None
        return StripePaymentReview(
            object_id=object_id,
            payment_intent_id=_expandable_id(obj.get("payment_intent")),
            charge_id=_expandable_id(obj.get("charge")),
            status=status,
            amount_minor=amount,
            currency=currency.upper(),
            event_at=event_at,
        )
