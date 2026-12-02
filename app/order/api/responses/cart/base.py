from decimal import Decimal
from pydantic import (
    BaseModel,
    ConfigDict, 
    computed_field,
)
from app.product.api.responses.book.for_cart import BookCartItemResponse
from app.shared.pricing import calculate_catalog_line_price, get_catalog_currency, to_minor_units

class CartItemDetailResponse(BaseModel):
    id: int
    quantity: int
    book: BookCartItemResponse

    @computed_field
    @property
    def total_price(self) -> Decimal:
        return calculate_catalog_line_price(
            self.book.price,
            self.book.discount_percent,
            self.quantity,
        ).total_amount

    @computed_field
    @property
    def total_minor_units(self) -> int:
        return to_minor_units(self.total_price)

    model_config = ConfigDict(from_attributes=True)


class CartResponse(BaseModel):
    items: list[CartItemDetailResponse]

    @computed_field
    @property
    def currency(self) -> str:
        return get_catalog_currency()

    @computed_field
    @property
    def total_amount(self) -> Decimal:
        return sum(
            (item.total_price for item in self.items),
            start=Decimal("0.00"),
        )

    @computed_field
    @property
    def total_items(self) -> int:
        return sum(item.quantity for item in self.items)

    model_config = ConfigDict(from_attributes=True)
