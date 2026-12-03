from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ConnectError

from app.core.config.shared.llm.failed import LLM_FAILED
from app.core.config.support.llm.faq import FAQ_DATA
from app.core.db.models import register_models
from app.support.dto.customer_chat import OrderSupportTopic
from app.support.models import ChatMessageSender, EscalationReason
from app.support.services.chat.order_help import detect_order_help
from app.support.usecase import escalation
from app.support.usecase.bot_answer import BotAnswerUC
from app.support.usecase.query_handlers.messages.filter import ChatMessagesFilterQH


@pytest.fixture
def chat():
    return SimpleNamespace(id=12, queued_at=None, manager_id=None)


@pytest.fixture
def message_repositories(chat):
    chats = SimpleNamespace(
        get_by_customer_id=AsyncMock(return_value=chat),
        get_by_is_not_closed=AsyncMock(return_value=chat),
        update_last_message_at=AsyncMock(),
        enqueue=AsyncMock(return_value=1),
    )
    saved = []

    async def save(message):
        message.id = len(saved) + 1
        message.created_at = datetime.now(UTC)
        saved.append(message)
        return message

    messages = SimpleNamespace(
        save=AsyncMock(side_effect=save),
        get_list_by_chat_and_customer_id=AsyncMock(return_value=saved),
    )
    return chats, messages


@pytest.fixture
def customer_chat(monkeypatch, message_repositories):
    chats, messages = message_repositories
    redis = SimpleNamespace(key=SimpleNamespace(remove=AsyncMock()))
    pubsub = SimpleNamespace(publish=AsyncMock())
    background_search = AsyncMock()
    monkeypatch.setattr(escalation, "publish_rmq", background_search)
    transaction = MagicMock()
    usecase = escalation.ChatEscalationUC(
        redis_keyspace=redis,
        redis_pubsub=pubsub,
        transaction=transaction,
        chat_repository=chats,
        message_repository=messages,
        activity=AsyncMock(),
    )
    return usecase, pubsub.publish, background_search


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "answer"),
    [(item["question"], item["answer"]) for item in FAQ_DATA]
    + [("Какие условия возврата?", FAQ_DATA[0]["answer"])],
)
async def test_exact_faq_uses_verified_article_without_enqueuing(
    customer_chat, message_repositories, question, answer
):
    usecase, publish, background_search = customer_chat
    chats, _ = message_repositories

    await usecase.handle_customer_message(7, question)

    assert publish.await_args.args[1] == {
        "type": "message",
        "data": {"id": 2, "sender": "bot", "content": answer},
    }
    assert "фото" not in answer
    chats.enqueue.assert_not_awaited()
    background_search.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "Позовите человека.",
        "Какие условия возврата? Позовите в чат человека.",
        "Можно мне оператора?",
        "Я хочу поговорить с человеком.",
        "Мне нужна помощь оператора.",
    ],
)
async def test_explicit_operator_request_goes_directly_to_queue(
    customer_chat, message_repositories, question
):
    usecase, publish, background_search = customer_chat
    chats, messages = message_repositories

    await usecase.handle_customer_message(7, question)

    chats.enqueue.assert_awaited_once_with(12, EscalationReason.OPERATOR_REQUEST, "Запрос оператора")
    assert publish.await_args.args[1] == {
        "type": "status",
        "data": {"status": "queued", "status_version": 1},
    }
    messages.save.assert_awaited_once()
    background_search.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "Как связаться с менеджером?",
        "Когда мне нужен оператор для возврата?",
        "Не зовите оператора, объясните сроки возврата.",
        "Хочу узнать условия возврата.",
    ],
)
async def test_general_support_question_goes_to_faq_search(
    customer_chat, message_repositories, question
):
    usecase, publish, background_search = customer_chat
    chats, messages = message_repositories

    await usecase.handle_customer_message(7, question)

    chats.enqueue.assert_not_awaited()
    messages.save.assert_awaited_once()
    publish.assert_awaited_once()
    assert background_search.await_args.kwargs["event"].message == question


@pytest.mark.asyncio
async def test_order_help_requires_confirmation_and_survives_reconnect(customer_chat, message_repositories):
    usecase, publish, background_search = customer_chat
    chats, messages = message_repositories

    await usecase.handle_customer_message(7, "Хочу вернуть книгу из заказа")

    action = {
        "type": "choose_order",
        "topic": "return",
        "description": "Хочу вернуть книгу из заказа.",
    }
    data = publish.await_args.args[1]["data"]
    assert data["action"] == action
    chats.enqueue.assert_not_awaited()
    background_search.assert_not_awaited()

    history_usecase = ChatMessagesFilterQH(messages)
    history = await history_usecase.get_customer_chat_history(7, active_chat_id=12)
    assert history[-1]["id"] == data["id"]
    assert history[-1]["action"] == action

    other_chat_history = await history_usecase.get_customer_chat_history(7, active_chat_id=13)
    assert "action" not in other_chat_history[-1]


@pytest.mark.parametrize(
    ("request_text", "topic"),
    [
        ("Вернуть деньги за книгу", OrderSupportTopic.RETURN),
        ("Можно мне оформить возврат?", OrderSupportTopic.RETURN),
        ("Хочу отменить оплаченный заказ", OrderSupportTopic.CANCEL),
        ("Отменить мой заказ", OrderSupportTopic.CANCEL),
        ("Не получается оплатить заказ", OrderSupportTopic.PAYMENT),
        ("Мне пришла бракованная книга", OrderSupportTopic.DEFECT),
        ("Что делать, если оплата не прошла?", None),
        ("Не хочу отменить заказ", None),
    ],
)
def test_order_actions_require_a_request(request_text, topic):
    order_help = detect_order_help(request_text)

    assert (order_help.topic if order_help else None) is topic


@pytest.mark.asyncio
async def test_customer_message_while_waiting_runs_no_bot(customer_chat, message_repositories, chat):
    usecase, publish, background_search = customer_chat
    chats, messages = message_repositories
    chat.queued_at = datetime.now(UTC)

    await usecase.handle_customer_message(7, "Какие условия возврата?")

    chats.enqueue.assert_not_awaited()
    messages.save.assert_awaited_once()
    publish.assert_awaited_once()
    background_search.assert_not_awaited()


@pytest.fixture
def faq_bot(message_repositories):
    chats, messages = message_repositories
    embedder = SimpleNamespace(embed=AsyncMock(return_value=[0.1, 0.2]))
    qdrant = SimpleNamespace(get_similar=AsyncMock())
    pubsub = SimpleNamespace(publish=AsyncMock())
    usecase = BotAnswerUC(chats, messages, MagicMock(), pubsub, qdrant, embedder)
    return usecase, pubsub.publish, embedder, qdrant


@pytest.mark.asyncio
async def test_semantic_faq_renders_current_article_instead_of_stale_payload(faq_bot):
    usecase, publish, _, qdrant = faq_bot
    article = FAQ_DATA[-1]
    qdrant.get_similar.return_value = [
        SimpleNamespace(payload={"question": "Удалённая статья", "answer": "Старый текст"}),
        SimpleNamespace(payload={"question": article["question"], "answer": "Приложите фото"}),
    ]

    await usecase.generate("Что делать с книгой с порванными страницами?", chat_id=12)

    assert publish.await_args.args[1]["data"]["content"] == article["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("service_unavailable", [False, True])
async def test_semantic_faq_without_article_uses_fallback(faq_bot, service_unavailable):
    usecase, publish, embedder, qdrant = faq_bot
    qdrant.get_similar.return_value = [SimpleNamespace(payload={"question": "Удалённая статья"})]
    if service_unavailable:
        embedder.embed.side_effect = ConnectError("Service is offline")

    await usecase.generate("Где оформляется подписка?", chat_id=12)

    assert publish.await_args.args[1]["data"]["content"] == LLM_FAILED


@pytest.mark.asyncio
async def test_pending_bot_answer_is_dropped_if_chat_was_enqueued(faq_bot, message_repositories, chat):
    usecase, publish, _, qdrant = faq_bot
    chats, messages = message_repositories
    chats.get_by_is_not_closed.side_effect = [
        chat,
        SimpleNamespace(queued_at=datetime.now(UTC), manager_id=None),
    ]
    qdrant.get_similar.return_value = []

    await usecase.generate("Где оформляется подписка?", chat_id=12)

    chats.get_by_is_not_closed.assert_awaited_with(12, for_update=True)
    messages.save.assert_not_awaited()
    publish.assert_not_awaited()
