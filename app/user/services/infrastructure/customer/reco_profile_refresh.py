import logging

from app.core.config.user.customer.personal_book_reco import VECTOR_FLAG_TTL
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.user.services.infrastructure.customer.reco_profile import (
    CustomerPersonalBooksRecoProfileCache,
    CustomerRecoKeys,
)
from app.user.services.infrastructure.taskiq.schedules.customer.base import ICustomerSchedulesPublisher

logger = logging.getLogger(__name__)

EVENT_VERSION_TTL = 86400 * 30


class CustomerRecoProfileRefresh:
    def __init__(
        self,
        redis: RedisClient,
        user_profile_cache: CustomerPersonalBooksRecoProfileCache,
        schedule_publisher: ICustomerSchedulesPublisher,
    ):
        self._redis = redis
        self._user_profile_cache = user_profile_cache
        self._schedule_publisher = schedule_publisher

    async def after_events_saved(self, user_id: int) -> None:
        try:
            await self._user_profile_cache.invalidate(user_id)
        except Exception:
            logger.exception("Failed to invalidate recommendation profile cache")

        try:
            await self._schedule_vector_update(user_id)
        except Exception:
            logger.exception("Failed to schedule recommendation vector update")

    async def _schedule_vector_update(self, user_id: int) -> None:
        version_key = CustomerRecoKeys.version(user_id)
        pending_key = CustomerRecoKeys.pending(user_id)

        await self._redis.string.incr(version_key)
        await self._redis.key.expire(version_key, EVENT_VERSION_TTL)

        is_new = await self._redis.string.add(pending_key, 1, ex=VECTOR_FLAG_TTL, nx=True)
        if is_new:
            try:
                await self._schedule_publisher.update_customer_reco_profile(user_id=user_id)
            except Exception:
                await self._redis.key.remove(pending_key)
                raise
        else:
            await self._redis.key.expire(pending_key, VECTOR_FLAG_TTL)
