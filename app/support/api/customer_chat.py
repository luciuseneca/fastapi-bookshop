from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Query

from app.support.api.requests.customer_chat import CustomerHandoffRequest
from app.support.dto.customer_chat import CustomerHandoffResult, SupportOrderPage
from app.support.usecase.customer_handoff import CustomerChatHandoff
from app.support.usecase.query_handlers.customer_orders import CustomerOrdersForSupportQH
from app.user.api.dependencies import auth_customer
from app.user.api.requests.customer.auth import CustomerAuthorizedREQT


customer_chat_router = APIRouter()


@customer_chat_router.get("/orders", summary="Заказы покупателя для обращения в поддержку")
@inject
async def get_orders_for_support(
    orders: FromDishka[CustomerOrdersForSupportQH],
    before_id: int | None = Query(default=None, gt=0, le=2**31 - 1),
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> SupportOrderPage:
    return await orders.execute(user_id=user.sub, before_id=before_id)


@customer_chat_router.post("/handoff", summary="Передать обращение оператору поддержки")
@inject
async def handoff_to_operator(
    body: CustomerHandoffRequest,
    handoff: FromDishka[CustomerChatHandoff],
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CustomerHandoffResult:
    return await handoff.execute(
        user_id=user.sub,
        description=body.description,
        order_id=body.order_id,
        request_id=body.request_id,
        topic=body.topic,
    )
