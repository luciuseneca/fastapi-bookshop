import asyncio
import json
import uuid
from collections.abc import AsyncIterator

from dishka import AsyncContainer, FromDishka
from dishka.integrations.fastapi import inject
from fastapi import (
    APIRouter,
    Depends,
    Query,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.websockets import WebSocketState
from sqlalchemy.ext.asyncio import AsyncSession

from app.user.api.cookies import set_auth_cookies
from app.user.api.dependencies import auth_user_ws
from app.user.api.responses.jwt.access import JwtAccessTokenRESP
from app.user.db.postgres.models import UserModel
from app.core.config.user.jwt.roles import AUTHORIZED_MANAGER, AUTHORIZED_CUSTOMER
from app.core.config.shared.redis.pubsub.listen_expired_keys import LISTEN_EXPIRED_KEYS_CHANNEL
from app.core.config.support.redis.keys.schat_active_msg import customer_active_msg_chat_key
from app.core.config.support.redis.keys.schat_manager_lock import SCHAT_MANAGER_LOCK_TTL, schat_manager_lock_key
from app.core.config.support.redis.pubsub import schat_channel, schat_customer_kick_channel
from app.core.db.postgres import db_helper
from app.shared.service.infrastructure.base import json_to_dict, to_json
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.shared.service.infrastructure.redis.pubsub import RedisPubsub
from app.support.api.customer_chat import customer_chat_router
from app.support.api.dependencies import get_current_manager
from app.support.api.requests.manager_login import ManagerLoginREQT
from app.support.api.responses.chat import ChatMessageRead, ChatRead
from app.support.api.responses.templates import (
    ReplyTemplateCreate,
    ReplyTemplateRead,
    ReplyTemplateUpdate,
)
from app.support.api.responses.websoket import (
    WSMessageActionEnum,
    WSMessageKeysEnum,
    WSMessageTypeEnum,
)
from app.support.db.sqlalchemy.repositories.chat import ChatSQLAlchemyRepository
from app.support.dto.customer_chat import SUPPORT_MESSAGE_MAX_CHARS
from app.support.exceptions.chat import ChatNotFound
from app.support.exceptions.manager import (
    ManagerAlreadyConnected,
    ManagerNotAssigned,
)
from app.support.exceptions.message import SChatCustomerMuted, TooManySChatMessages
from app.support.service import ManagerChatService, ManagerReplyTemplateService
from app.support.usecase.close import CloseChatUC
from app.support.usecase.escalation import ChatEscalationUC
from app.support.usecase.manager.assign_to_chat import AssignManagerToChatUC
from app.support.usecase.manager.handle_messages import HandleManagerMessageUC
from app.support.usecase.manager.leave_chat import ManagerLeaveChatUC
from app.support.usecase.manager.login import ManagerLoginUC
from app.support.usecase.query_handlers.filter import ChatFilterQH
from app.support.usecase.query_handlers.messages.filter import ChatMessagesFilterQH

support_router = APIRouter(prefix="/support", tags=["Support"])
support_router.include_router(customer_chat_router)


def extract_ws_action(raw_text: str) -> str:
    """Клиент шлёт либо сырой текст (обычное сообщение), либо JSON вида {"action": ...}."""
    try:
        payload = json_to_dict(raw_text)
    except json.JSONDecodeError:
        return WSMessageTypeEnum.MESSAGE

    if not isinstance(payload, dict):
        return WSMessageTypeEnum.MESSAGE

    return payload.get(WSMessageKeysEnum.ACTION, WSMessageTypeEnum.MESSAGE)


async def write_messages_to_chat(
    chat_channel: str,
    user_kick_channel: str,
    chat_session_id: str,
    chat_active_time_key: str,
    messages: AsyncIterator[dict],
    websocket: WebSocket,
):
    try:
        async for message in messages:
            channel = message["channel"]
            data = message["data"]

            if channel == LISTEN_EXPIRED_KEYS_CHANNEL:
                if data == chat_active_time_key:
                    await websocket.close(
                        code=status.WS_1001_GOING_AWAY,
                        reason="session closed due to inactivity",
                    )
                    break
                continue

            if channel == user_kick_channel:
                if data != chat_session_id:
                    await websocket.close(
                        code=status.WS_1008_POLICY_VIOLATION,
                        reason="connected from another device",
                    )
                    break
                continue

            if websocket.client_state != WebSocketState.CONNECTED:
                break

            if channel == chat_channel:
                await websocket.send_text(data)
    except (asyncio.CancelledError, RuntimeError):
        pass


async def write_messages_to_manager_chat(
    messages: AsyncIterator[dict],
    websocket: WebSocket,
):
    try:
        async for message in messages:
            data = message["data"]

            if websocket.client_state != WebSocketState.CONNECTED:
                break

            await websocket.send_text(data)
    except (asyncio.CancelledError, RuntimeError):
        pass


@support_router.websocket("/ws")
@inject
async def support_chat_customer_ws(
    websocket: WebSocket,
    redis_pubsub: FromDishka[RedisPubsub],
    container: FromDishka[AsyncContainer],
    resume_chat_id: int | None = Query(default=None, gt=0, le=2**31 - 1),
):
    user = await auth_user_ws(websocket)

    if user.role != AUTHORIZED_CUSTOMER:
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="user role required",
        )
        return

    user_id = int(user.sub)
    chat_session_id = str(uuid.uuid4())

    await websocket.accept()

    async with container() as request_container:
        chat_filter_qh = await request_container.get(ChatFilterQH)
        if resume_chat_id is None:
            user_chat = await chat_filter_qh.get_or_create_customer_chat(user_id=user_id)
        else:
            user_chat = await chat_filter_qh.get_customer_chat(user_id, resume_chat_id)
        if user_chat is None or user_chat.is_closed:
            await websocket.close(reason="chat closed")
            return

    chat_id = user_chat.id
    chat_channel = schat_channel(chat_id)
    kick_channel = schat_customer_kick_channel(user_id)
    async with redis_pubsub.subscription(chat_channel, kick_channel, LISTEN_EXPIRED_KEYS_CHANNEL) as messages:
        await redis_pubsub.publish(kick_channel, chat_session_id)

        async with container() as request_container:
            chat_filter_qh = await request_container.get(ChatFilterQH)
            chat_messages_filter_qh = await request_container.get(ChatMessagesFilterQH)
            user_chat = await chat_filter_qh.get_customer_chat(user_id, chat_id)
            if user_chat is None or user_chat.is_closed:
                await websocket.close(reason="chat closed")
                return
            history = await chat_messages_filter_qh.get_customer_chat_messages(
                user_id, chat_id, allow_actions=True,
            )

        await websocket.send_text(
            to_json({
                WSMessageKeysEnum.TYPE: WSMessageTypeEnum.HISTORY,
                "data": {
                    **history.model_dump(mode="json", exclude_none=True),
                    "chat_id": user_chat.id,
                    "status": user_chat.support_status,
                    "status_version": user_chat.status_version,
                },
            })
        )

        task = asyncio.create_task(write_messages_to_chat(
            websocket=websocket,
            chat_channel=chat_channel,
            user_kick_channel=kick_channel,
            chat_active_time_key=customer_active_msg_chat_key(user_id=user_id),
            chat_session_id=chat_session_id,
            messages=messages,
        ))

        try:
            await receive_customer_messages(websocket, container, user_id, chat_id)
        except WebSocketDisconnect:
            pass
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


async def receive_customer_messages(
    websocket: WebSocket, container: AsyncContainer, user_id: int, chat_id: int,
) -> None:
    while True:
        user_text = await websocket.receive_text()
        action = extract_ws_action(user_text)

        async with container() as request_container:
            if action == WSMessageActionEnum.CLOSE:
                close_chat_uc = await request_container.get(CloseChatUC)

                try:
                    await close_chat_uc.by_customer(user_id=user_id, expected_chat_id=chat_id)
                except ChatNotFound:
                    pass

                await websocket.close(reason="chat closed")
                return

            if action == WSMessageTypeEnum.MESSAGE and user_text.strip():
                user_text = user_text.strip()
                if len(user_text) > SUPPORT_MESSAGE_MAX_CHARS:
                    await websocket.send_text(to_json({
                        WSMessageKeysEnum.TYPE: WSMessageTypeEnum.ERROR,
                        "data": f"Сообщение должно содержать до {SUPPORT_MESSAGE_MAX_CHARS} символов.",
                    }))
                    continue
                chat_escalation_uc = await request_container.get(ChatEscalationUC)
                try:
                    await chat_escalation_uc.handle_customer_message(
                        user_id=user_id, user_text=user_text, expected_chat_id=chat_id,
                    )
                except ChatNotFound as err:
                    await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=err.msg)
                    return
                except (TooManySChatMessages, SChatCustomerMuted) as err:
                    await websocket.send_text(
                        to_json({WSMessageKeysEnum.TYPE: WSMessageTypeEnum.ERROR, "data": err.msg})
                    )


@support_router.websocket("/ws/manager/{chat_id}")
@inject
async def support_chat_manager_ws(
    chat_id: int,
    websocket: WebSocket,
    redis_pubsub: FromDishka[RedisPubsub],
    redis_keyspace: FromDishka[RedisClient],
    container: FromDishka[AsyncContainer],
):
    auth_manager = await auth_user_ws(websocket)

    if auth_manager.role != AUTHORIZED_MANAGER:
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="manager role required",
        )
        return

    manager_id = int(auth_manager.sub)

    async with redis_pubsub.subscription(schat_channel(chat_id)) as messages:
        async with container() as request_container:
            chat_repository = await request_container.get(ChatSQLAlchemyRepository)
            can_join = await chat_repository.can_manager_join(chat_id=chat_id, manager_id=manager_id)

        if not can_join:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=ManagerNotAssigned.msg)
            return

        manager_session_id = str(uuid.uuid4())
        manager_lock_key = schat_manager_lock_key(chat_id)

        lock_acquired = await redis_keyspace.string.add(
            manager_lock_key,
            manager_session_id,
            ex=SCHAT_MANAGER_LOCK_TTL,
            nx=True,
        )
        if not lock_acquired:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason=ManagerAlreadyConnected.msg,
            )
            return

        task = None
        try:
            await websocket.accept()
            task = asyncio.create_task(write_messages_to_manager_chat(
                websocket=websocket,
                messages=messages,
            ))

            while True:
                manager_text = await websocket.receive_text()
                action = extract_ws_action(manager_text)

                try:
                    async with container() as request_container:
                        if action == WSMessageActionEnum.CLOSE:
                            close_chat_uc = await request_container.get(CloseChatUC)
                            await close_chat_uc.by_manager(chat_id=chat_id, manager_id=manager_id)
                        elif action == WSMessageActionEnum.LEAVE:
                            manager_leave_chat_uc = await request_container.get(ManagerLeaveChatUC)
                            await manager_leave_chat_uc.execute(
                                manager_id=manager_id,
                                chat_id=chat_id,
                            )
                        else:
                            if action == WSMessageTypeEnum.MESSAGE and manager_text:
                                handle_manager_messages_uc = await request_container.get(HandleManagerMessageUC)
                                await handle_manager_messages_uc.execute(
                                    chat_id=chat_id,
                                    manager_id=manager_id,
                                    manager_text=manager_text,
                                )
                            continue
                except (ChatNotFound, ManagerNotAssigned) as err:
                    await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=err.msg)
                else:
                    await websocket.close()
                break
        except WebSocketDisconnect:
            pass
        finally:
            try:
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
            finally:
                await redis_keyspace.eval(
                    "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end",
                    keys=[manager_lock_key],
                    args=[manager_session_id],
                )


@support_router.post(
    "/manager/login",
    response_model=JwtAccessTokenRESP,
    summary="Вход Менеджера Поддержки",
)
@inject
async def manager_login(
    body: ManagerLoginREQT,
    response: Response,
    manager_login_uc: FromDishka[ManagerLoginUC],
):
    jwt = await manager_login_uc.execute(body)

    set_auth_cookies(response, jwt.refresh_token)
    return JwtAccessTokenRESP(access_token=jwt.access_token)


@support_router.get(
    "/manager/chats",
    response_model=list[ChatRead],
)
async def get_manager_chats(
    status_filter: str = Query(..., alias="status", pattern="^(queue|active|closed)$"),
    user: UserModel = Depends(get_current_manager),
    db: AsyncSession = Depends(db_helper.session_getter),
):
    return await ManagerChatService.get_chats(
        db=db,
        manager=user,
        status_filter=status_filter,
    )


@support_router.post(
    "/manager/chats/{chat_id}/assign",
    response_model=ChatRead,
)
@inject
async def assign_chat(
    chat_id: int,
    assign_manager_to_chat_uc: FromDishka[AssignManagerToChatUC],
    user: UserModel = Depends(get_current_manager),
):
    return await assign_manager_to_chat_uc.execute(manager_id=user.id, chat_id=chat_id)


@support_router.post(
    "/manager/chats/{chat_id}/close",
    response_model=ChatRead,
)
@inject
async def close_chat(
    chat_id: int,
    close_chat_uc: FromDishka[CloseChatUC],
    user: UserModel = Depends(get_current_manager),
):
    return await close_chat_uc.by_manager(chat_id=chat_id, manager_id=user.id)


@support_router.get(
    "/manager/templates",
    response_model=list[ReplyTemplateRead],
)
async def get_reply_templates(
    user: UserModel = Depends(get_current_manager),
    db: AsyncSession = Depends(db_helper.session_getter),
):
    return await ManagerReplyTemplateService.get_templates(db=db, manager=user)


@support_router.post(
    "/manager/templates",
    response_model=ReplyTemplateRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_reply_template(
    body: ReplyTemplateCreate,
    user: UserModel = Depends(get_current_manager),
    db: AsyncSession = Depends(db_helper.session_getter),
):
    return await ManagerReplyTemplateService.create_template(
        db=db,
        manager=user,
        data=body,
    )


@support_router.patch(
    "/manager/templates/{template_id}",
    response_model=ReplyTemplateRead,
)
async def update_reply_template(
    template_id: int,
    body: ReplyTemplateUpdate,
    user: UserModel = Depends(get_current_manager),
    db: AsyncSession = Depends(db_helper.session_getter),
):
    return await ManagerReplyTemplateService.update_template(
        db=db,
        manager=user,
        template_id=template_id,
        data=body,
    )


@support_router.delete(
    "/manager/templates/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_reply_template(
    template_id: int,
    user: UserModel = Depends(get_current_manager),
    db: AsyncSession = Depends(db_helper.session_getter),
):
    await ManagerReplyTemplateService.delete_template(
        db=db,
        manager=user,
        template_id=template_id,
    )


@support_router.get(
    "/manager/chats/{chat_id}/messages",
    response_model=list[ChatMessageRead],
)
async def get_chat_history(
    chat_id: int,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: UserModel = Depends(get_current_manager),
    db: AsyncSession = Depends(db_helper.session_getter),
):
    return await ManagerChatService.get_chat_history(
        db=db,
        manager=user,
        chat_id=chat_id,
        limit=limit,
        offset=offset,
    )
