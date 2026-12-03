import json
from uuid import uuid4

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
)
from pydantic import BaseModel, Field

from app.agents.config.base import (
    AGENT_CHAT_HISTORY_KEY,
    AGENT_CHAT_HISTORY_MAX_MESSAGES,
    AGENT_CHAT_HISTORY_TTL,
    AGENT_SHOWN_BOOKS_KEY,
    AGENT_SHOWN_BOOKS_MAX,
)
from app.agents.search import BookSearchCriteria
from app.shared.service.infrastructure.redis.clients import RedisClient


class RedisAgentChatHistory:
    """Sliding-window dialog memory in Redis (per user, with TTL).

    Only user/assistant turns are persisted — tool calls and tool results
    stay inside a single graph run.
    """

    def __init__(self, redis: RedisClient):
        self._redis = redis

    @staticmethod
    def _key(user_id: int) -> str:
        return AGENT_CHAT_HISTORY_KEY.format(user_id=user_id)

    async def load(self, user_id: int) -> list[BaseMessage]:
        raw = await self._redis.string.get(self._key(user_id))

        if not raw:
            return []

        messages: list[BaseMessage] = []

        for item in json.loads(raw):
            if item["role"] == "user":
                messages.append(HumanMessage(content=item["content"]))
            else:
                messages.append(AIMessage(content=item["content"]))

        return messages

    async def append(
        self,
        user_id: int,
        user_message: str,
        assistant_message: str,
    ) -> None:
        raw = await self._redis.string.get(self._key(user_id))
        history: list[dict] = json.loads(raw) if raw else []

        history.append({"role": "user", "content": user_message})
        history.append({"role": "assistant", "content": assistant_message})

        history = history[-AGENT_CHAT_HISTORY_MAX_MESSAGES:]

        await self._redis.string.add(
            self._key(user_id),
            json.dumps(history, ensure_ascii=False),
            ex=AGENT_CHAT_HISTORY_TTL,
        )


class ShownBookSelection(BaseModel):
    id: str
    book_ids: list[int]
    author_ids: list[int]
    criteria: BookSearchCriteria
    excluded_author_ids: list[int]


class ShownBooksState(BaseModel):
    seen: dict[int, str] = Field(default_factory=dict)
    latest: ShownBookSelection | None = None


class ShownBooksTracker:
    """Keep the displayed editions and the ordered last selection per customer."""

    def __init__(self, redis: RedisClient):
        self._redis = redis

    async def load(self, user_id: int) -> ShownBooksState:
        raw = await self._redis.string.get(AGENT_SHOWN_BOOKS_KEY.format(user_id=user_id))
        return ShownBooksState.model_validate_json(raw) if raw else ShownBooksState()

    async def record(
        self,
        user_id: int,
        state: ShownBooksState,
        displayed: dict[int, str],
        author_ids: list[int],
        criteria: BookSearchCriteria,
        excluded_author_ids: list[int],
    ) -> str:
        latest = ShownBookSelection(
            id=uuid4().hex,
            book_ids=list(displayed),
            author_ids=author_ids,
            criteria=criteria,
            excluded_author_ids=excluded_author_ids,
        )
        seen = {**state.seen, **displayed}
        updated = ShownBooksState(seen=dict(list(seen.items())[-AGENT_SHOWN_BOOKS_MAX:]), latest=latest)
        await self._redis.string.add(
            AGENT_SHOWN_BOOKS_KEY.format(user_id=user_id),
            updated.model_dump_json(),
            ex=AGENT_CHAT_HISTORY_TTL,
        )
        return latest.id
