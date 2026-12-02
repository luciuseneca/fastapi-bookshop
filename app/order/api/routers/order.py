from typing import Annotated, TypedDict

import stripe
from dishka.integrations.fastapi import FromDishka, inject
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import DBAPIError

from app.user.api.dependencies import auth_customer
from app.user.api.requests.customer.auth import CustomerAuthorizedREQT
from app.core.config.base import get_settings
from app.order.api.requests.order.create import OrderCreateREQT
from app.order.api.routers.pages import OrderPathID, render_checkout_status_page
from app.order.db.models.order import OrderStatusENUM, PaymentStatusENUM
from app.order.dto.order.checkout import CheckoutResultDTO
from app.order.dto.order.stripe_checkout import StripeCheckoutWebhook
from app.order.dto.order.stripe_post_payment import StripePostPaymentWebhook
from app.order.usecase.order.buy_cart import BuyCart
from app.order.usecase.order.customer_checkout import CustomerOrderCheckout, OrderCheckoutStatusDTO
from app.order.usecase.order.purchase import BuyBooks
from app.order.usecase.order.reconcile import ReconcileOrderCheckout

settings = get_settings()

order_router = APIRouter(prefix="/orders", tags=["⚜ Заказы"])

CheckoutKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r"^[!-~]+$",
        description="Reuse this client-generated key when retrying the same purchase.",
    ),
]


class CheckoutResponse(TypedDict):
    order_id: int
    payment_id: int
    order_status: OrderStatusENUM
    payment_status: PaymentStatusENUM
    checkout_url: str | None


def _checkout_response(result: CheckoutResultDTO) -> CheckoutResponse:
    return {
        "order_id": result.order_id,
        "payment_id": result.payment_id,
        "order_status": result.order_status,
        "payment_status": result.payment_status,
        "checkout_url": result.stripe_checkout_url,
    }


@order_router.post(
    "",
    summary="Купить Книги",
    status_code=status.HTTP_201_CREATED,
)
@inject
async def purchase_books_router(
    data: OrderCreateREQT,
    idempotency_key: CheckoutKey,
    purchase: FromDishka[BuyBooks],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CheckoutResponse:
    result = await purchase.buy(user_id=user.sub, order_data=data, idempotency_key=idempotency_key)

    return _checkout_response(result)


@order_router.post(
    "/from-cart",
    summary="Купить Книги Из Корзины",
    status_code=status.HTTP_201_CREATED,
)
@inject
async def purchase_cart_router(
    idempotency_key: CheckoutKey,
    purchase: FromDishka[BuyCart],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CheckoutResponse:
    result = await purchase.buy(user_id=user.sub, idempotency_key=idempotency_key)

    return _checkout_response(result)


@order_router.post(
    "/webhook",
    summary="Stripe Webhook",
    include_in_schema=False,
)
@inject
async def stripe_webhook_router(
    request: Request,
    reconciliation: FromDishka[ReconcileOrderCheckout],
):
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")
    if not sig_header:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="missing signature",
        )

    try:
        event = stripe.Webhook.construct_event(
            payload=payload,
            sig_header=sig_header,
            secret=settings.stripe.webhook_secret,
        )
        event_data = event.to_dict()
        webhook = StripeCheckoutWebhook.from_payload(event_data)
        post_payment = StripePostPaymentWebhook.from_payload(event_data) if webhook is None else None
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid payload",
        )
    except stripe.SignatureVerificationError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid signature",
        )

    try:
        if webhook is not None:
            await reconciliation.process_webhook(webhook)
        elif post_payment is not None:
            await reconciliation.process_post_payment(post_payment)
    except DBAPIError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="payment reconciliation temporarily unavailable",
        ) from None

    return {"status": "ok"}


@order_router.get("/success", response_class=HTMLResponse, include_in_schema=False)
@order_router.get("/cancel", response_class=HTMLResponse, include_in_schema=False)
async def checkout_return_router(
    request: Request,
    order_id: Annotated[int, Query(gt=0, le=2_147_483_647)],
) -> HTMLResponse:
    return render_checkout_status_page(request, order_id)


@order_router.get("/{order_id}/status", summary="Статус оплаты заказа")
@inject
async def checkout_status_router(
    order_id: OrderPathID,
    response: Response,
    checkout: FromDishka[CustomerOrderCheckout],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> OrderCheckoutStatusDTO:
    return _customer_checkout_response(await checkout.get(order_id, user.sub), response)


@order_router.post("/{order_id}/checkout", summary="Повторить создание сессии оплаты заказа")
@inject
async def retry_checkout_router(
    order_id: OrderPathID,
    response: Response,
    checkout: FromDishka[CustomerOrderCheckout],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> OrderCheckoutStatusDTO:
    return _customer_checkout_response(await checkout.retry(order_id, user.sub), response)


def _customer_checkout_response(result: OrderCheckoutStatusDTO | None, response: Response) -> OrderCheckoutStatusDTO:
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="order not found",
            headers={"Cache-Control": "no-store"},
        )
    response.headers["Cache-Control"] = "no-store"
    return result
