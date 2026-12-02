from decimal import Decimal
from app.product.api.responses.book.pricing import CatalogBookPricingResponse


class WishlistItemsResponse(CatalogBookPricingResponse):
    id: int
    slug: str
    title: str
    img: str | None
