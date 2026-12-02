from app.product.api.responses.book.pricing import CatalogBookPricingResponse


class BookCartItemResponse(CatalogBookPricingResponse):
    id: int
    slug: str
    title: str
    img: str | None
    quantity: int  # остаток на складе
    is_available: bool
