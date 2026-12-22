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


def fail(breaker, times=1, kind=ErrorKind.TIMEOUT):
    for _ in range(times):
        breaker.failed(kind)


def refused(breaker):
    try:
        breaker.start()
    except ProviderError as error:
        assert error.kind is ErrorKind.PAUSED
        return True
    return False


def test_it_pauses_after_enough_failures_in_a_row(breaker):
    fail(breaker, 2)
    breaker.succeeded()
    fail(breaker, 2)
    assert (breaker.status, refused(breaker)) == ("ok", False)
    fail(breaker)
    assert (breaker.status, refused(breaker)) == ("paused", True)


def test_after_the_pause_one_request_is_the_test(breaker, clock):
    fail(breaker, 3)
    clock.now += 29
    assert refused(breaker)
    clock.now += 1
    assert breaker.status == "testing"
    assert [refused(breaker) for _ in range(3)] == [False, True, True]
    breaker.succeeded()
    assert (breaker.status, breaker.failures) == ("ok", 0)


def test_a_failed_test_starts_the_next_pause(breaker, clock):
    fail(breaker, 3)
    clock.now += 30
    breaker.start()
    clock.now += 10
    fail(breaker)
    assert breaker.seconds_left == 30


def test_a_test_that_never_reports_does_not_pause_for_ever(breaker, clock):
    fail(breaker, 3)
    clock.now += 30
    breaker.start()
    clock.now += 30
    assert not refused(breaker)


@pytest.mark.parametrize(
    "kind",
    [
        ErrorKind.INVALID_REQUEST,
        ErrorKind.AUTH_FAILED,
        ErrorKind.MODEL_MISSING,
        ErrorKind.RATE_LIMITED,
        ErrorKind.OVERLOADED,
    ],
)
def test_errors_that_do_not_mean_broken(breaker, kind):
    fail(breaker, 10, kind)
    assert (breaker.status, breaker.failures) == ("ok", 0)


def test_when_the_gateway_itself_was_too_busy_the_test_is_still_open(breaker, clock):
    fail(breaker, 3)
    clock.now += 30
    breaker.start()
    fail(breaker, kind=ErrorKind.OVERLOADED)
    assert breaker.status == "testing"
    assert [refused(breaker) for _ in range(2)] == [False, True]


def test_zero_turns_it_off(clock):
    breaker = Breaker("groq", max_failures=0, pause_seconds=30)
    fail(breaker, 100)
    assert breaker.status == "ok"
