import hashlib
import json
import logging

from app.agents.config.base import AGENT_CANDIDATE_CACHE_KEY, AGENT_CANDIDATE_CACHE_TTL
from app.shared.service.infrastructure.redis.clients import RedisClient

logger = logging.getLogger(__name__)


class BookCandidateCache:
    """Share the ranking of public semantic search queries."""

    def __init__(self, redis: RedisClient):
        self._redis = redis

    @staticmethod
    def _key(query: str) -> str:
        digest = hashlib.sha256(query.encode("utf-8")).hexdigest()
        return AGENT_CANDIDATE_CACHE_KEY.format(digest=digest)

    async def get(self, query: str) -> list[int]:
        try:
            raw = await self._redis.string.get(self._key(query))
            ids = json.loads(raw) if raw else []
            if isinstance(ids, list) and all(type(book_id) is int for book_id in ids):
                return ids
        except Exception:
            logger.warning("book candidate cache read failed")
        return []

    async def set(self, query: str, ids: list[int]) -> None:
        if ids:
            try:
                await self._redis.string.add(
                    self._key(query), json.dumps(ids), ex=AGENT_CANDIDATE_CACHE_TTL,
                )
            except Exception:
                logger.warning("book candidate cache write failed")
