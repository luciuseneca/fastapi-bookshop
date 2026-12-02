from datetime import datetime, timezone
from typing import Annotated, TypedDict

import stripe
from dishka.integrations.fastapi import FromDishka, inject
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    status,
)

from app.user.api.dependencies import auth_customer
from app.user.api.requests.customer.auth import CustomerAuthorizedREQT
from app.user.db.postgres.repositories.sqlalchemy import CustomerSQLAlchemyREPO
from app.core.config.base import get_settings
from app.core.db.postgres import SessionDependency
from app.order.api.requests.order.create import OrderCreateREQT
from app.order.db.models.order import OrderStatusENUM, PaymentStatusENUM
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.dto.order.checkout import CheckoutResultDTO
from app.order.dto.order.stripe_checkout import StripeCheckout
from app.order.service.infrastructure.stripe_checkout import StripeCheckoutGateway
from app.order.usecase.order.buy_cart import BuyCart
from app.order.usecase.order.purchase import BuyBooks
from app.order.usecase.order.reconcile import ReconcileOrderCheckout
from app.product.db.postgres.repositories.sqlalchemy.book import BookSQLAlchemyREPO
from app.shared.db.postgres.repositories.sqlalchemy.transaction import SQLAlchemyTransaction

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
async def purchase_books_router(
    data: OrderCreateREQT,
    session: SessionDependency,
    idempotency_key: CheckoutKey,
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CheckoutResponse:
    purchase = BuyBooks(
        transaction=SQLAlchemyTransaction(session),
        book_repository=BookSQLAlchemyREPO(session),
        user_repository=CustomerSQLAlchemyREPO(session),
        order_repository=OrderSQLAlchemyRepository(session),
        stripe_checkout=StripeCheckoutGateway(settings.stripe.secret_key),
    )
    result = await purchase.buy(user_id=user.sub, order_data=data, idempotency_key=idempotency_key)

    return _checkout_response(result)


@order_router.post(
    "/from-cart",
    summary="Купить Книги Из Корзины",
    status_code=status.HTTP_201_CREATED,
)
async def purchase_cart_router(
    session: SessionDependency,
    idempotency_key: CheckoutKey,
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CheckoutResponse:
    buy_books = BuyBooks(
        transaction=SQLAlchemyTransaction(session),
        book_repository=BookSQLAlchemyREPO(session),
        user_repository=CustomerSQLAlchemyREPO(session),
        order_repository=OrderSQLAlchemyRepository(session),
        stripe_checkout=StripeCheckoutGateway(settings.stripe.secret_key),
    )
    purchase = BuyCart(
        cart_repository=CartSQLAlchemyRepository(session),
        buy_books=buy_books,
    )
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

    try:
        event = stripe.Webhook.construct_event(
            payload=payload,
            sig_header=sig_header,
            secret=settings.stripe.webhook_secret,
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid payload",
        )
    except stripe.error.SignatureVerificationError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid signature",
        )

    if event["type"] in {
        "checkout.session.completed",
        "checkout.session.async_payment_succeeded",
        "checkout.session.expired",
    }:
        checkout = StripeCheckout.from_payload(
            event["data"]["object"].to_dict(),
            paid_at=datetime.fromtimestamp(event["created"], tz=timezone.utc),
        )
        if checkout is not None:
            await reconciliation.apply(checkout)

    return {"status": "ok"}


@order_router.get(
    "/success",
    summary="Страница Успешной Оплаты",
)
async def order_success_router(order_id: int):
    return {"message": f"Заказ {order_id} успешно оплачен!"}


@order_router.get(
    "/cancel",
    summary="Страница Отмены Оплаты",
)
async def order_cancel_router(order_id: int):
    return {"message": f"Оплата заказа {order_id} отменена"}
