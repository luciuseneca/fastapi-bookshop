from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.core.config.base import StripeSettings
from app.order.dto.order.stripe_checkout import StripeCheckout


@pytest.mark.parametrize("configured, requested", [(30, 35), (60, 60), (1440, 1439)])
def test_checkout_request_keeps_margin_at_stripe_limits(configured, requested):
    settings = StripeSettings(secret_key="test", webhook_secret="test", checkout_ttl_minutes=configured)
    assert settings.checkout_request_ttl_minutes == requested


@pytest.mark.parametrize("configured", [29, 1441])
def test_checkout_settings_reject_ttl_outside_stripe_limits(configured):
    with pytest.raises(ValidationError, match="checkout_ttl_minutes"):
        StripeSettings(secret_key="test", webhook_secret="test", checkout_ttl_minutes=configured)


def test_stripe_checkout_reads_provider_expiration_in_utc():
    expires_at = 1_800_000_000
    payload = {
        "id": "cs_test",
        "object": "checkout.session",
        "mode": "payment",
        "metadata": {"order_id": "1", "payment_id": "2"},
        "amount_total": 100,
        "currency": "usd",
        "expires_at": expires_at,
    }
    checkout = StripeCheckout.from_payload(payload)
    assert checkout is not None
    assert checkout.expires_at == datetime.fromtimestamp(expires_at, tz=timezone.utc)
    assert StripeCheckout.from_payload({**payload, "expires_at": str(expires_at)}) is None
