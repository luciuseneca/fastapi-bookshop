from contextlib import asynccontextmanager

import redis.asyncio as redis
from app.shared.service.infrastructure.base import to_json
from typing import Union

class RedisPubsub:
    def __init__(self, redis_connection: redis.Redis):
        self.redis = redis_connection

    async def publish(self, channel: str, payload: Union[dict, str]) -> None:
        data = payload if isinstance(payload, str) else to_json(payload)
        await self.redis.publish(channel, data)

    async def subscribe(self, *channels: str):
        async with self.subscription(*channels) as messages:
            async for message in messages:
                yield message

    @asynccontextmanager
    async def subscription(self, *channels: str):
        async with self.redis.pubsub() as pubsub:
            await pubsub.subscribe(*channels)
            stream = pubsub.listen()
            pending_channels = set(channels)
            buffered_messages = []
            while pending_channels:
                message = await anext(stream)
                if message["type"] == "subscribe":
                    pending_channels.discard(message["channel"])
                elif message["type"] == "message":
                    buffered_messages.append(message)

            async def messages():
                for message in buffered_messages:
                    yield {"channel": message["channel"], "data": message["data"]}
                async for message in stream:
                    if message["type"] == "message":
                        yield {"channel": message["channel"], "data": message["data"]}

            yield messages()
