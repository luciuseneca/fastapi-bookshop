import json
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from app.order.db.models.order import OrderModel
from app.product.db.postgres.models.book import BookModel
from app.shared.pricing import calculate_catalog_line_price, get_catalog_currency

if TYPE_CHECKING:
    # direct import would create a circular chain:
    # cart model -> client models -> cart model
    from app.order.db.models.cart import CartModel


def book_to_dict(book: BookModel, score: float | None = None) -> dict[str, Any]:
    pricing = calculate_catalog_line_price(book.price, book.discount_percent)
    data: dict[str, Any] = {
        "id": book.id,
        "title": book.title,
        "author": book.author.name if book.author else None,
        "category": book.category.title if book.category else None,
        "unit_price": str(pricing.unit_price),
        "currency": pricing.currency,
        "rating": str(book.rating),
        "issue_year": book.issue_year,
        "description": (book.description or "")[:300],
    }

    if score is not None:
        data["relevance_score"] = round(score, 3)

    return data


def order_to_dict(order: OrderModel) -> dict[str, Any]:
    payment = order.payment
    return {
        "order_id": order.id,
        "status": order.status.value,
        "total_amount": str(order.total_amount),
        "currency": payment.currency if payment else None,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "payment_status": payment.status.value if payment else None,
        "items": [
            {
                "book_id": item.book_id,
                "title": item.book.title if item.book else None,
                "quantity": item.quantity,
                "unit_price": str(item.price),
            }
            for item in order.items
        ],
    }


def cart_to_dict(cart: "CartModel | None") -> dict[str, Any]:
    items = []
    total = Decimal("0.00")

    for item in cart.items if cart is not None else ():
        book = item.book
        pricing = calculate_catalog_line_price(
            book.price if book else Decimal("0.00"),
            book.discount_percent if book else None,
            item.quantity,
        )
        total += pricing.total_amount

        items.append({
            "book_id": item.book_id,
            "title": book.title if book else None,
            "author": book.author.name if book and book.author else None,
            "quantity": item.quantity,
            "unit_price": str(pricing.unit_price),
            "subtotal": str(pricing.total_amount),
        })

    return {"items": items, "total_amount": str(total), "currency": get_catalog_currency()}


def to_tool_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)
