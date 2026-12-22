"""Starting while Redis is down or its address is wrong."""

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.redis_client import open_redis


async def test_the_gateway_starts_without_redis_and_says_so(caplog):
    async with open_redis("rediss://default:the-password@127.0.0.1:1") as redis:
        assert "Check REDIS_URL" in caplog.text
        assert "the-password" not in caplog.text
        with pytest.raises(RedisConnectionError):
            await redis.ping()


async def test_an_address_that_is_not_for_redis_stops_the_start():
    with pytest.raises(ValueError, match="scheme"):
        async with open_redis("https://something.upstash.io"):
            pass
