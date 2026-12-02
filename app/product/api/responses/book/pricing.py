from decimal import Decimal
from pydantic import BaseModel, ConfigDict, computed_field
from app.shared.pricing import calculate_catalog_line_price, get_catalog_currency

class CatalogBookPricingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    price: Decimal
    discount_percent: int | None = None

    @computed_field
    @property
    def unit_price(self) -> Decimal:
        return calculate_catalog_line_price(self.price, self.discount_percent).unit_price

    @computed_field
    @property
    def currency(self) -> str:
        return get_catalog_currency()