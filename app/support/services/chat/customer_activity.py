from app.core.config.support.redis.keys.rate_limit_schat import (
    RATE_LIMIT_MSG_SCHAT_MAX,
    RATE_LIMIT_MSG_SCHAT_TTL,
    SCHAT_MUTE_TTL,
    SCHAT_VIOLATIONS_MAX,
    SCHAT_VIOLATIONS_TTL,
    rate_limit_msg_schat_key,
    schat_mute_key,
    schat_violations_key,
)
from app.core.config.support.redis.keys.schat_active_msg import (
    CUSTOMER_ACTIVE_MSG_SCHAT_TLL,
    customer_active_msg_chat_key,
)
from app.shared.service.infrastructure.redis.clients import RedisClient
from app.support.exceptions.message import SChatCustomerMuted, TooManySChatMessages


class CustomerChatActivity:
    def __init__(self, redis_keyspace: RedisClient):
        self._redis = redis_keyspace

    async def touch(self, user_id: int) -> None:
        await self._redis.string.add(
            customer_active_msg_chat_key(user_id),
            str(user_id),
            ex=CUSTOMER_ACTIVE_MSG_SCHAT_TLL,
        )

    async def check_rate_limit(self, user_id: int) -> None:
        if await self._redis.key.exists(schat_mute_key(user_id)):
            raise SChatCustomerMuted()

        key = rate_limit_msg_schat_key(user_id)
        count = await self._redis.string.incr(key)
        if count == 1:
            await self._redis.string.expire(key, RATE_LIMIT_MSG_SCHAT_TTL)
        if count > RATE_LIMIT_MSG_SCHAT_MAX:
            await self._register_spam_violation(user_id)
            raise TooManySChatMessages()

    async def _register_spam_violation(self, user_id: int) -> None:
        key = schat_violations_key(user_id)
        violations = await self._redis.string.incr(key)
        if violations == 1:
            await self._redis.string.expire(key, SCHAT_VIOLATIONS_TTL)
        if violations >= SCHAT_VIOLATIONS_MAX:
            await self._redis.string.add(schat_mute_key(user_id), "1", ex=SCHAT_MUTE_TTL)
            await self._redis.key.remove(key)
            raise SChatCustomerMuted()
