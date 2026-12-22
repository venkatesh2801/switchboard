"""Several gateways that act as one, with real Redis: docker compose up, then pytest -m db."""

import asyncio
import os
import uuid

import pytest

from app import breaker as breaker_module
from app.breaker import Breaker, SharedState
from app.providers.base import ErrorKind, ProviderError
from app.redis_client import open_redis

pytestmark = pytest.mark.db
URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6380/0")
PAUSE = 0.2


@pytest.fixture(autouse=True)
def always_renew(monkeypatch):
    monkeypatch.setattr(breaker_module, "RENEW_SECONDS", 0)


@pytest.fixture
async def gateways():
    """Twenty gateways that use the same provider, which nobody else uses."""
    provider = f"test-{uuid.uuid4()}"
    async with open_redis(URL) as redis:
        yield [Breaker(provider, 3, PAUSE, SharedState(redis)) for _ in range(20)]
        await redis.delete(f"breaker:{provider}")


async def may_ask(gateway):
    try:
        await gateway.check()
        await gateway.start()
    except ProviderError as error:
        assert error.kind is ErrorKind.PAUSED
        assert 0 < error.retry_after <= PAUSE
        return False
    return True


async def all_may_ask(gateways):
    return await asyncio.gather(*map(may_ask, gateways))


async def fail(*gateways):
    for gateway in gateways:
        await gateway.failed(ErrorKind.TIMEOUT)


async def test_failures_at_different_gateways_add_up(gateways):
    await fail(*gateways[:2])
    assert all(await all_may_ask(gateways))
    await fail(gateways[2])
    assert not any(await all_may_ask(gateways))


async def test_a_success_at_one_gateway_counts_for_all(gateways):
    first, second, third, *_ = gateways
    await fail(first, first)
    assert await may_ask(second)
    await second.succeeded()
    await fail(first, third)
    assert all(await all_may_ask(gateways))


async def test_after_the_pause_one_request_of_all_gateways_is_the_test(gateways):
    await fail(*gateways[:3])
    assert not any(await all_may_ask(gateways))
    await asyncio.sleep(PAUSE)
    allowed = await all_may_ask(gateways)
    assert allowed.count(True) == 1

    await gateways[allowed.index(True)].succeeded()
    assert all(await all_may_ask(gateways))
    assert [gateway.failures for gateway in gateways] == [0] * 20


async def test_a_failed_test_begins_the_next_pause_for_all(gateways):
    await fail(*gateways[:3])
    await asyncio.sleep(PAUSE)
    assert await may_ask(gateways[5])
    await asyncio.sleep(PAUSE / 2)
    await fail(gateways[5])
    await asyncio.sleep(PAUSE / 2 + 0.02)  # the first pause would be over now
    assert not any(await all_may_ask(gateways))


async def test_an_answer_that_is_not_a_success_ends_the_pause_but_not_the_count(gateways):
    await fail(*gateways[:3])
    await gateways[2].failed(ErrorKind.RATE_LIMITED)
    assert all(await all_may_ask(gateways))
    await fail(gateways[1])
    assert not any(await all_may_ask(gateways))


async def test_when_the_gateway_itself_was_too_busy_another_one_may_test(gateways):
    await fail(*gateways[:3])
    await asyncio.sleep(PAUSE)
    first, second, third, *_ = gateways
    assert await may_ask(first)
    assert not await may_ask(second)
    await first.failed(ErrorKind.OVERLOADED)
    assert [await may_ask(second), await may_ask(third)] == [True, False]


async def test_a_new_gateway_learns_about_a_pause_that_already_began(gateways):
    await fail(*gateways[:3])
    late = gateways[-1]
    assert late.status == "ok"
    await late.renew()
    assert (late.status, late.failures) == ("paused", 3)


async def test_without_redis_each_gateway_decides_alone():
    async with open_redis(URL) as redis:
        gateway = Breaker("test-alone", 3, PAUSE, SharedState(redis))
        redis.connection_pool.connection_kwargs["port"] = 1  # nothing listens there
        await redis.connection_pool.disconnect()
        await fail(gateway, gateway, gateway)
        assert not await may_ask(gateway)
        await asyncio.sleep(PAUSE)
        assert [await may_ask(gateway), await may_ask(gateway)] == [True, False]
        await gateway.succeeded()
        assert await may_ask(gateway)
