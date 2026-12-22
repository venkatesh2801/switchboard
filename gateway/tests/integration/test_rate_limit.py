"""The rate limiter against real Redis: docker compose up, then pytest -m db."""

import asyncio
import os
import secrets
import uuid

import pytest

from app.rate_limit import RateLimiter
from app.redis_client import open_redis

pytestmark = pytest.mark.db
URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6380/0")


@pytest.fixture
async def redis():
    async with open_redis(URL) as client:
        yield client


@pytest.fixture
async def key_id(redis):
    """An id no real key has, so your own counters are never touched."""
    key_id = -secrets.randbits(62)
    yield key_id
    await redis.delete(f"rate:{key_id}")


def new_id():
    return str(uuid.uuid4())


async def test_requests_at_the_same_moment_get_exactly_the_limit(redis, key_id):
    # Two limiters with their own connections stand in for two gateways.
    async with open_redis(URL) as other:
        limiters = [RateLimiter(redis), RateLimiter(other)]
        decisions = await asyncio.gather(
            *(limiters[i % 2].check(key_id, 20, new_id()) for i in range(100))
        )
    allowed = [d for d in decisions if d.allowed]
    assert len(allowed) == 20
    assert sorted(d.remaining for d in allowed) == list(range(20))
    assert all(59 < d.retry_after_seconds <= 60 for d in decisions if not d.allowed)


async def test_places_free_up_one_by_one_as_the_window_slides(redis, key_id):
    limiter = RateLimiter(redis, window_seconds=0.6)
    assert (await limiter.check(key_id, 2, new_id())).allowed
    await asyncio.sleep(0.3)
    assert (await limiter.check(key_id, 2, new_id())).allowed

    refused = await limiter.check(key_id, 2, new_id())
    assert not refused.allowed
    await asyncio.sleep(refused.retry_after_seconds + 0.01)
    # Only the first request has left the window, so only one place is free.
    assert (await limiter.check(key_id, 2, new_id())).allowed
    assert not (await limiter.check(key_id, 2, new_id())).allowed


async def test_refused_requests_do_not_extend_the_wait(redis, key_id):
    limiter = RateLimiter(redis, window_seconds=0.4)
    assert (await limiter.check(key_id, 1, new_id())).allowed
    waits = [(await limiter.check(key_id, 1, new_id())).retry_after_seconds for _ in range(5)]
    assert waits == sorted(waits, reverse=True)
    assert await redis.zcard(f"rate:{key_id}") == 1


async def test_a_repeated_request_is_counted_once(redis, key_id):
    limiter = RateLimiter(redis)
    same = new_id()
    assert (await limiter.check(key_id, 1, same)).allowed
    assert (await limiter.check(key_id, 1, same)).allowed
    assert not (await limiter.check(key_id, 1, new_id())).allowed


async def test_after_lowering_the_limit_the_wait_is_long_enough(redis, key_id):
    limiter = RateLimiter(redis, window_seconds=0.6)
    for _ in range(3):
        await limiter.check(key_id, 3, new_id())
        await asyncio.sleep(0.1)
    refused = await limiter.check(key_id, 1, new_id())  # all three must leave first
    await asyncio.sleep(refused.retry_after_seconds + 0.01)
    assert (await limiter.check(key_id, 1, new_id())).allowed


async def test_keys_do_not_share_a_limit_and_idle_keys_are_forgotten(redis, key_id):
    limiter = RateLimiter(redis, window_seconds=0.2)
    assert (await limiter.check(key_id, 1, new_id())).allowed
    assert (await limiter.check(key_id - 1, 1, new_id())).allowed
    await asyncio.sleep(0.25)
    assert not await redis.exists(f"rate:{key_id}", f"rate:{key_id - 1}")
