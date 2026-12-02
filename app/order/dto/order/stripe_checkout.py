from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True, slots=True)
class CheckoutReconciliationCandidate:
    order_id: int
    payment_id: int
    session_id: str | None
    created_at: datetime
    checkout_expires_at: int | None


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

    @classmethod
    def from_payload(cls, data: Mapping, *, paid_at: datetime | None = None) -> "StripeCheckout | None":
        metadata = data.get("metadata") or {}
        session_id = data.get("id")
        if data.get("mode") != "payment" or not session_id:
            return None

        try:
            order_id = int(metadata["order_id"])
            payment_id = int(metadata["payment_id"])
        except (KeyError, TypeError, ValueError):
            return None

        intent = data.get("payment_intent")
        if isinstance(intent, Mapping):
            charge = intent.get("latest_charge")
            if paid_at is None and isinstance(charge, Mapping) and charge.get("created") is not None:
                paid_at = datetime.fromtimestamp(charge["created"], tz=timezone.utc)
            intent = intent.get("id")

        currency = data.get("currency")
        return cls(
            session_id=session_id,
            order_id=order_id,
            payment_id=payment_id,
            status=data.get("status"),
            payment_status=data.get("payment_status"),
            amount_total=data.get("amount_total"),
            currency=currency.upper() if currency else None,
            payment_intent_id=intent,
            paid_at=paid_at,
        )

    @property
    def succeeded(self) -> bool:
        return self.payment_status == "paid" or (
            self.status == "complete"
            and self.payment_status == "no_payment_required"
            and self.amount_total == 0
        )

    @property
    def expired(self) -> bool:
        return self.status == "expired" and self.payment_status == "unpaid"
