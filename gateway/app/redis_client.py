"""The shared Redis connection. Redis holds counters that change on every request."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff


@asynccontextmanager
async def open_redis(url: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(
        url,
        socket_connect_timeout=1,
        socket_timeout=1,
        # One more try, because a kept connection is dead after Redis restarts.
        retry=Retry(NoBackoff(), 1),
    )
    async with client:
        await client.ping()  # a wrong address stops startup
        yield client
