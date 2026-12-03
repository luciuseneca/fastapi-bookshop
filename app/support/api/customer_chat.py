from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import APIRouter, Depends, Path, Query

from app.support.api.requests.customer_chat import CustomerHandoffRequest
from app.support.dto.customer_chat import CustomerHandoffResult, SupportOrderPage
from app.support.exceptions.chat import ChatNotFound
from app.support.usecase.customer_handoff import CustomerChatHandoff
from app.support.usecase.query_handlers.customer_orders import CustomerOrdersForSupportQH
from app.support.usecase.query_handlers.filter import ChatFilterQH, ClosedChatPage
from app.support.usecase.query_handlers.messages.filter import ChatMessagesFilterQH, CustomerChatMessagePage
from app.user.api.dependencies import auth_customer
from app.user.api.requests.customer.auth import CustomerAuthorizedREQT


customer_chat_router = APIRouter()


@customer_chat_router.get("/history", summary="Завершённые обращения покупателя")
@inject
async def get_closed_chat_history(
    chats: FromDishka[ChatFilterQH],
    before_id: int | None = Query(default=None, gt=0, le=2**31 - 1),
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> ClosedChatPage:
    return await chats.get_closed_customer_chats(user.sub, before_id)


@customer_chat_router.get("/chats/{chat_id}/messages", summary="Сообщения в обращении покупателя")
@inject
async def get_customer_chat_messages(
    chats: FromDishka[ChatFilterQH],
    messages: FromDishka[ChatMessagesFilterQH],
    chat_id: int = Path(gt=0, le=2**31 - 1),
    before_id: int | None = Query(default=None, gt=0, le=2**31 - 1),
    user: CustomerAuthorizedREQT = Depends(auth_customer),
) -> CustomerChatMessagePage:
    chat = await chats.get_customer_chat(user.sub, chat_id)
    if chat is None:
        raise ChatNotFound()
    return await messages.get_customer_chat_messages(
        user.sub, chat.id, before_id=before_id, allow_actions=chat.support_status == "bot",
    )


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
