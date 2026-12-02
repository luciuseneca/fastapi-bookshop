from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from app.core.config.base import get_settings

PRICE_PRECISION = 2
_PRICE_UNIT = Decimal(1).scaleb(-PRICE_PRECISION)


@dataclass(frozen=True, slots=True)
class CatalogLinePrice:
    unit_price: Decimal
    total_amount: Decimal
    currency: str


def get_catalog_currency() -> str:
    return get_settings().app.catalog_currency


def discounted_amount(base_price, discount_percent):
    """Apply a percentage to either a Decimal amount or a SQL expression."""
    return base_price * (100 - discount_percent) / 100


def calculate_catalog_line_price(
    base_price: Decimal,
    discount_percent: int | None,
    quantity: int = 1,
) -> CatalogLinePrice:
    unit_price = discounted_amount(base_price, discount_percent or 0).quantize(
        _PRICE_UNIT,
        rounding=ROUND_HALF_UP,
    )
    return CatalogLinePrice(
        unit_price=unit_price,
        total_amount=unit_price * quantity,
        currency=get_catalog_currency(),
    )


def to_minor_units(amount: Decimal) -> int:
    units = amount.scaleb(PRICE_PRECISION)
    if units != units.to_integral_value():
        raise ValueError("price must be rounded to the currency's minor unit")
    return int(units)
