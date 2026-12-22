"""When a provider is paused, and what ends the pause."""

from types import SimpleNamespace

import pytest

from app import breaker as breaker_module
from app.breaker import Breaker
from app.providers.base import ErrorKind, ProviderError


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=1000)
    monkeypatch.setattr(breaker_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


@pytest.fixture
def breaker(clock):
    return Breaker("groq", max_failures=3, pause_seconds=30)


async def fail(breaker, times=1, kind=ErrorKind.TIMEOUT):
    for _ in range(times):
        await breaker.failed(kind)


async def refused(breaker):
    try:
        await breaker.start()
    except ProviderError as error:
        assert error.kind is ErrorKind.PAUSED
        return True
    return False


async def test_it_pauses_after_enough_failures_in_a_row(breaker):
    await fail(breaker, 2)
    await breaker.succeeded()
    await fail(breaker, 2)
    assert (breaker.status, await refused(breaker)) == ("ok", False)
    await fail(breaker)
    assert (breaker.status, await refused(breaker)) == ("paused", True)


async def test_after_the_pause_one_request_is_the_test(breaker, clock):
    await fail(breaker, 3)
    clock.now += 29
    assert await refused(breaker)
    clock.now += 1
    assert breaker.status == "testing"
    assert [await refused(breaker) for _ in range(3)] == [False, True, True]
    await breaker.succeeded()
    assert (breaker.status, breaker.failures) == ("ok", 0)


async def test_a_failed_test_starts_the_next_pause(breaker, clock):
    await fail(breaker, 3)
    clock.now += 30
    await breaker.start()
    clock.now += 10
    await fail(breaker)
    assert breaker.seconds_left == 30


async def test_a_test_that_never_reports_does_not_pause_for_ever(breaker, clock):
    await fail(breaker, 3)
    clock.now += 30
    await breaker.start()
    clock.now += 30
    assert not await refused(breaker)


@pytest.mark.parametrize(
    "kind",
    [
        ErrorKind.INVALID_REQUEST,
        ErrorKind.AUTH_FAILED,
        ErrorKind.MODEL_MISSING,
        ErrorKind.TOO_LARGE,
        ErrorKind.RATE_LIMITED,
        ErrorKind.OVERLOADED,
    ],
)
async def test_errors_that_do_not_mean_broken(breaker, kind):
    await fail(breaker, 10, kind)
    assert (breaker.status, breaker.failures) == ("ok", 0)


async def test_when_the_gateway_itself_was_too_busy_the_test_is_still_open(breaker, clock):
    await fail(breaker, 3)
    clock.now += 30
    await breaker.start()
    await fail(breaker, kind=ErrorKind.OVERLOADED)
    assert breaker.status == "testing"
    assert [await refused(breaker) for _ in range(2)] == [False, True]


async def test_zero_turns_it_off(clock):
    breaker = Breaker("groq", max_failures=0, pause_seconds=30)
    await fail(breaker, 100)
    assert breaker.status == "ok"
