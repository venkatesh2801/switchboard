"""The cache against real Redis: docker compose up, then pytest -m db."""

import asyncio
import os
import uuid

import pytest

from app.cache import ResponseCache
from app.redis_client import open_redis

pytestmark = pytest.mark.db
URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6380/0")
REPLY = {"choices": [{"message": {"content": "வணக்கம் 👋"}, "finish_reason": "stop"}]}


async def test_a_reply_comes_back_unchanged_until_it_expires():
    key = f"cache:test:{uuid.uuid4()}"
    async with open_redis(URL) as redis:
        cache = ResponseCache(redis, ttl_seconds=1)
        assert await cache.get(key) is None
        await cache.put(key, REPLY)
        assert await cache.get(key) == REPLY
        await asyncio.sleep(1.1)
        assert await cache.get(key) is None
