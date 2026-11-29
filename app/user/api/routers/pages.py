from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from app.shared.api.templates import templates

customer_pages_router = APIRouter(include_in_schema=False)


@customer_pages_router.get("/auth", response_class=HTMLResponse)
async def auth_page(request: Request):
    """Вход / регистрация с подтверждением по OTP."""
    return templates.TemplateResponse(
        request=request,
        name="customer/auth.html",
    )


@customer_pages_router.get("/interests", response_class=HTMLResponse)
async def customer_interests_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="customer/interests.html",
    )
