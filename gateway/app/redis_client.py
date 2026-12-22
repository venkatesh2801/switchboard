"""The shared Redis connection. Redis holds counters that change on every request."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

logger = logging.getLogger("switchboard")


@asynccontextmanager
async def open_redis(url: str, connect_seconds: float = 1) -> AsyncIterator[Redis]:
    client = Redis.from_url(
        url,
        socket_connect_timeout=connect_seconds,
        socket_timeout=1,
        # One more try, because a kept connection is dead after Redis restarts.
        retry=Retry(NoBackoff(), 1),
    )
    async with client:
        try:
            await client.ping()
        except RedisError as exc:
            # The same rules as for an outage later on: only keys with a rate limit need Redis.
            logger.error("Can't reach Redis, starting without it. Check REDIS_URL: %s", exc)
        yield client
