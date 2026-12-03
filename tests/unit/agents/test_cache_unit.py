import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.cache import BookCandidateCache
from app.agents.config.base import AGENT_CANDIDATE_CACHE_TTL


@pytest.mark.asyncio
async def test_cache_stores_only_ranked_ids_and_keeps_query_order():
    storage = AsyncMock()
    cache = BookCandidateCache(SimpleNamespace(string=storage))

    await cache.set("Python для начинающих", [8, 3])
    key, payload = storage.add.await_args.args
    assert json.loads(payload) == [8, 3]
    assert storage.add.await_args.kwargs == {"ex": AGENT_CANDIDATE_CACHE_TTL}
    storage.get.side_effect = {key: payload}.get

    assert await cache.get("Python для начинающих") == [8, 3]
    assert await cache.get("для начинающих Python") == []


@pytest.mark.asyncio
async def test_empty_results_and_invalid_cache_entries():
    storage = AsyncMock()
    cache = BookCandidateCache(SimpleNamespace(string=storage))

    await cache.set("книги про космос", [])
    storage.add.assert_not_awaited()
    storage.get.return_value = '{"answer": "готовый ответ"}'
    assert await cache.get("книги про космос") == []
