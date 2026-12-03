import logging
from typing import AsyncIterator

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy.exc import SQLAlchemyError

from app.agents.cache import BookCandidateCache
from app.agents.config.base import (
    AGENT_MESSAGE_MAX_CHARS,
    AGENT_MESSAGE_TOO_LONG_MESSAGE,
    AGENT_TURN_BUSY_MESSAGE,
)
from app.agents.db.repositories.books import AgentBooksSQLAlchemyREPO
from app.agents.graph.builder import ANSWER_NODES, build_agent_graph
from app.agents.graph.state import AgentIntentENUM
from app.agents.llm import AgentLLMFactory
from app.agents.memory import RedisAgentChatHistory, ShownBooksState, ShownBooksTracker
from app.agents.ratelimit import AgentRateLimiter
from app.agents.recommendations import BookRecommendations, NO_BOOKS, match_book_action
from app.agents.search import BookSearch, BookSearchResult
from app.agents.serializers import to_tool_json
from app.agents.smalltalk import match_smalltalk
from app.agents.tools.books import build_book_tools
from app.agents.tools.cart import build_cart_tools
from app.agents.tools.orders import build_order_tools, describe_order_status
from app.order.db.sqlalchemy.repositories.cart import CartSQLAlchemyRepository
from app.order.db.sqlalchemy.repositories.order import OrderSQLAlchemyRepository
from app.order.usecase.cart.add_item import AddBookToCart
from app.product.db.qdrant.repositories.books import BooksQdrantREPO
from app.shared.service.infrastructure.ollama.embedder import OllamaEmbedder

logger = logging.getLogger(__name__)

RECURSION_LIMIT = 25
CHAT_ERROR_MESSAGE = "Не получилось обработать запрос, попробуйте ещё раз."


class AgentChatService:
    """Assembles the per-request agent graph and streams the answer as SSE events.

    Events:
      token — next chunk of the assistant's answer text
      tool  — a tool was executed (data: tool name)
      done  — final full answer and optional book cards or checked order
      error — something went wrong
    """

    def __init__(
        self,
        llm_factory: AgentLLMFactory,
        embedder: OllamaEmbedder,
        books_qdrant_repo: BooksQdrantREPO,
        agent_books_repo: AgentBooksSQLAlchemyREPO,
        order_repo: OrderSQLAlchemyRepository,
        add_to_cart_uc: AddBookToCart,
        history: RedisAgentChatHistory,
        shown_books: ShownBooksTracker | None = None,
        cart_repo: CartSQLAlchemyRepository | None = None,
        rate_limiter: AgentRateLimiter | None = None,
        candidate_cache: BookCandidateCache | None = None,
    ):
        self._llm_factory = llm_factory
        self._order_repo = order_repo
        self._add_to_cart_uc = add_to_cart_uc
        self._history = history
        self._shown_books = shown_books
        self._cart_repo = cart_repo
        self._rate_limiter = rate_limiter
        self._book_search = BookSearch(agent_books_repo, books_qdrant_repo, embedder, candidate_cache)
        self._recommendations = BookRecommendations(
            self._book_search, agent_books_repo, shown_books, add_to_cart_uc,
        )

    def _build_graph(self, user_id: int, shown: dict[int, str]):
        order_tools = build_order_tools(
            order_repo=self._order_repo,
            user_id=user_id,
        )
        cart_tools = build_cart_tools(
            add_to_cart_uc=self._add_to_cart_uc,
            user_id=user_id,
            cart_repo=self._cart_repo,
        )

        return build_agent_graph(
            chat_model=self._llm_factory.chat_model(),
            router_model=self._llm_factory.router_model(),
            small_chat_model=self._llm_factory.small_chat_model(),
            book_tools=build_book_tools(self._book_search, shown=shown),
            cart_search_tools=build_book_tools(self._book_search),
            order_tools=order_tools,
            cart_tools=cart_tools,
        )

    async def stream_chat(
        self,
        user_id: int,
        message: str,
        order_id: int | None = None,
        book_selection_id: str | None = None,
    ) -> AsyncIterator[dict]:
        # rate limit first: counts EVERY message (even refused ones),
        # so a loop spamming oversized texts still hits the limits
        if self._rate_limiter is not None:
            refusal = await self._rate_limiter.check(user_id)
            if refusal is not None:
                yield {"event": "token", "data": refusal}
                yield {"event": "done", "data": to_tool_json({"answer": refusal})}
                return

        # oversized message — polite refusal, no LLM, not saved to history
        if len(message.strip()) > AGENT_MESSAGE_MAX_CHARS:
            refusal = AGENT_MESSAGE_TOO_LONG_MESSAGE.format(
                max_chars=AGENT_MESSAGE_MAX_CHARS,
            )
            yield {"event": "token", "data": refusal}
            yield {"event": "done", "data": to_tool_json({"answer": refusal})}
            return

        if self._rate_limiter is not None:
            # one turn at a time: a burst of messages must not run in parallel
            if not await self._rate_limiter.acquire_turn(user_id):
                yield {"event": "token", "data": AGENT_TURN_BUSY_MESSAGE}
                yield {
                    "event": "done",
                    "data": to_tool_json({"answer": AGENT_TURN_BUSY_MESSAGE}),
                }
                return

        try:
            turn = (
                self._stream_turn(user_id, message, book_selection_id)
                if order_id is None
                else self._stream_order_status(user_id, message, order_id)
            )
            async for event in turn:
                yield event
        finally:
            # released on completion, errors AND client disconnect
            if self._rate_limiter is not None:
                await self._rate_limiter.release_turn(user_id)

    async def _stream_order_status(
        self,
        user_id: int,
        message: str,
        order_id: int,
    ) -> AsyncIterator[dict]:
        try:
            order = await self._order_repo.get_by_id_for_customer(
                order_id=order_id, user_id=user_id, load_items=False,
            )
        except SQLAlchemyError:
            logger.error("agent order lookup failed")
            yield {"event": "error", "data": to_tool_json({"message": CHAT_ERROR_MESSAGE})}
            return

        if order is None:
            answer = "Заказ не найден. Проверьте номер и попробуйте ещё раз."
            result = {"answer": answer}
        else:
            answer = describe_order_status(order.id, order.status)
            result = {"answer": answer, "order_id": order.id, "order_summary": answer}

        await self._history.append(
            user_id=user_id, user_message=message, assistant_message=answer,
        )
        yield {"event": "token", "data": answer}
        yield {"event": "done", "data": to_tool_json(result)}

    async def _stream_turn(
        self,
        user_id: int,
        message: str,
        book_selection_id: str | None,
    ) -> AsyncIterator[dict]:
        history = await self._history.load(user_id)
        last_assistant = next(
            (
                msg.content
                for msg in reversed(history)
                if isinstance(msg, AIMessage) and isinstance(msg.content, str)
            ),
            None,
        )

        # trivial messages (greetings, thanks, emoji) — canned reply, no LLM;
        # short answers to the assistant's question fall through to the LLM
        canned = match_smalltalk(message, last_assistant_message=last_assistant)
        if canned is not None:
            yield {"event": "token", "data": canned}
            await self._history.append(
                user_id=user_id,
                user_message=message,
                assistant_message=canned,
            )
            yield {"event": "done", "data": to_tool_json({"answer": canned})}
            return

        try:
            shown = await self._shown_books.load(user_id) if self._shown_books else ShownBooksState()
            action = match_book_action(message)
            if action is not None:
                result = await self._recommendations.follow_up(
                    user_id, shown, action, book_selection_id,
                )
                yield await self._complete_turn(user_id, message, result)
                return

            graph = self._build_graph(user_id, shown.seen)
            state_input = {"messages": [*history, HumanMessage(content=message)]}
            answer_parts: list[str] = []
            answer_node = ""
            checked_orders: dict[int, dict] = {}
            book_searches: list[BookSearchResult] = []
            searched_books = False

            async for chunk, metadata in graph.astream(
                state_input,
                stream_mode="messages",
                config={"recursion_limit": RECURSION_LIMIT},
            ):
                node = metadata.get("langgraph_node", "")

                # tool finished (ToolNode emits ToolMessage)
                if node.endswith("_tools"):
                    tool_name = getattr(chunk, "name", None)
                    if node == "book_search_tools" and isinstance(chunk, ToolMessage):
                        searched_books = True
                        if isinstance(chunk.artifact, BookSearchResult):
                            book_searches.append(chunk.artifact)
                    if (
                        isinstance(chunk, ToolMessage)
                        and tool_name == "get_order"
                        and chunk.artifact is not None
                    ):
                        checked_orders[chunk.artifact["order_id"]] = chunk.artifact
                    yield {
                        "event": "tool",
                        "data": to_tool_json({"name": tool_name}),
                    }
                    # a new LLM turn starts after tools
                    answer_parts.clear()
                    continue

                if node not in ANSWER_NODES:
                    continue

                # streaming models yield AIMessageChunk, others a full AIMessage
                if not isinstance(chunk, AIMessage):
                    continue

                # skip tool-call chunks, stream only answer text
                if getattr(chunk, "tool_call_chunks", None) or chunk.tool_calls:
                    continue

                if not chunk.content:
                    continue

                answer_parts.append(chunk.content)
                answer_node = node
                if node != AgentIntentENUM.BOOK_SEARCH.value:
                    yield {"event": "token", "data": chunk.content}

            result = {"answer": "".join(answer_parts)}
            if searched_books:
                result = {"answer": NO_BOOKS}
                if book_searches:
                    search = next((search for search in book_searches if search.ids), book_searches[0])
                    books = await self._book_search.current_books(
                        search.criteria, candidate_ids=search.ids, shown=shown.seen,
                    )
                    result = await self._recommendations.present(user_id, shown, books, search.criteria)
            elif result["answer"] and answer_node == AgentIntentENUM.ORDER_STATUS.value and len(checked_orders) == 1:
                result.update(next(iter(checked_orders.values())))

            yield await self._complete_turn(user_id, message, result)
        except Exception:
            logger.error("agent chat failed")
            yield {
                "event": "error",
                "data": to_tool_json({"message": CHAT_ERROR_MESSAGE}),
            }

    async def _complete_turn(self, user_id: int, message: str, result: dict) -> dict:
        answer = result["answer"]
        if books := result.get("books"):
            lines = [
                f"{position}. {book['title']}" + (f" — {book['author']}" if book["author"] else "")
                for position, book in enumerate(books, start=1)
            ]
            answer = "\n".join([answer, *lines])
        if answer:
            await self._history.append(
                user_id=user_id,
                user_message=message,
                assistant_message=answer,
            )

        return {"event": "done", "data": to_tool_json(result)}
