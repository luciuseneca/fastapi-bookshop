from typing import Annotated

from fastapi import APIRouter, Path, Request
from fastapi.responses import HTMLResponse
from app.shared.api.templates import templates

order_pages_router = APIRouter(include_in_schema=False)

OrderPathID = Annotated[int, Path(gt=0, le=2_147_483_647)]


@order_pages_router.get("/orders/{order_id}", response_class=HTMLResponse)
async def checkout_status_page(request: Request, order_id: OrderPathID) -> HTMLResponse:
    return render_checkout_status_page(request, order_id)


def render_checkout_status_page(request: Request, order_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="order/checkout_status.html",
        context={"order_id": order_id},
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@order_pages_router.get("/cart", response_class=HTMLResponse)
async def cart_page(request: Request):
    """Корзина пользователя."""
    return templates.TemplateResponse(
        request=request,
        name="order/cart.html",
    )


@order_pages_router.get("/wishlist", response_class=HTMLResponse)
async def wishlist_page(request: Request):
    """Избранные книги пользователя."""
    return templates.TemplateResponse(
        request=request,
        name="order/wishlist.html",
    )
