import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from app.agents.service import AgentChatService
from app.agents.tools.orders import build_order_tools
from app.order.db.models.order import OrderStatusENUM


def make_service(order):
    history = SimpleNamespace(load=AsyncMock(return_value=[]), append=AsyncMock())
    repository = Mock(get_by_id_for_customer=AsyncMock(return_value=order))
    service = AgentChatService(
        llm_factory=None,
        embedder=None,
        books_qdrant_repo=None,
        agent_books_repo=None,
        order_repo=repository,
        add_to_cart_uc=None,
        history=history,
    )
    return service, repository, history


async def chat_result(service, message, **params):
    events = [event async for event in service.stream_chat(user_id=12, message=message, **params)]
    assert events[-1]["event"] == "done"
    return json.loads(events[-1]["data"])


@pytest.mark.asyncio
@pytest.mark.parametrize("found", [True, False])
async def test_selected_order_checks_customer_scope_without_llm(found):
    order = SimpleNamespace(id=25, status=OrderStatusENUM.REFUND_REQUIRED) if found else None
    service, repository, history = make_service(order)

    result = await chat_result(service, "Проверьте заказ №25", order_id=25)

    repository.get_by_id_for_customer.assert_awaited_once_with(order_id=25, user_id=12, load_items=False)
    history.append.assert_awaited_once_with(
        user_id=12, user_message="Проверьте заказ №25", assistant_message=result["answer"],
    )
    if found:
        assert result == {
            "answer": "Заказ №25 ожидает возврата средств.",
            "order_id": 25,
            "order_summary": "Заказ №25 ожидает возврата средств.",
        }
    else:
        assert "не найден" in result["answer"]
        assert set(result) == {"answer"}


@pytest.mark.asyncio
@pytest.mark.parametrize("found", [True, False])
async def test_free_text_handoff_uses_verified_tool_result(found, monkeypatch):
    order = SimpleNamespace(
        id=25, status=OrderStatusENUM.REFUND_REQUIRED, total_amount=100, payment=None,
        created_at=None, items=[],
    ) if found else None
    service, repository, _ = make_service(order)
    get_order, _ = build_order_tools(repository, user_id=12)

    lookup = AIMessage(content="", tool_calls=[{
        "type": "tool_call",
        "id": "call",
        "name": "get_order",
        "args": {"order_id": 25},
    }])
    answer = AIMessage(content="Вот информация по заказу №25.")
    graph = StateGraph(MessagesState)
    graph.add_node("lookup", lambda _: {"messages": [lookup]})
    graph.add_node("order_status_tools", ToolNode([get_order]))
    graph.add_node("order_status", lambda _: {"messages": [answer]})
    graph.add_edge(START, "lookup")
    graph.add_edge("lookup", "order_status_tools")
    graph.add_edge("order_status_tools", "order_status")
    graph.add_edge("order_status", END)

    compiled = graph.compile()
    monkeypatch.setattr(service, "_build_graph", lambda *_: compiled)
    result = await chat_result(service, "Что с заказом №25?")

    repository.get_by_id_for_customer.assert_awaited_once_with(order_id=25, user_id=12)
    assert "№25" in result["answer"]
    if found:
        assert result["order_id"] == 25
        assert result["order_summary"] == "Заказ №25 ожидает возврата средств."
    else:
        assert set(result) == {"answer"}
