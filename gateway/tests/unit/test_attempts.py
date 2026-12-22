"""When to try again, when to switch, and which error to report."""

from types import SimpleNamespace

import pytest

from app import attempts
from app.attempts import ask_providers, complete, wait_before_retry
from app.catalog import ModelAlias
from app.errors import GatewayError
from app.providers.base import ErrorKind, ProviderError
from app.request_log import RequestRecord
from app.schemas import ChatCompletionRequest

BODY = ChatCompletionRequest(model="alias", messages=[{"role": "user", "content": "hi"}])
OK = {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
NO_ROOM = GatewayError(429, "no", "insufficient_quota", "budget_exceeded")


def failed(kind=ErrorKind.FAILED, **details):
    return ProviderError(kind, str(kind), **details)


class Provider:
    """Gives the listed results in order."""

    def __init__(self, *results):
        self.results = list(results)
        self.bodies = []

    async def chat_completion(self, body):
        self.bodies.append(body)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class Budgets:
    """Has room for a number of holds, and remembers how each one ended."""

    def __init__(self, room=100):
        self.room = room
        self.settled = []

    async def hold(self, key, target, body):
        if self.room == 0:
            raise NO_ROOM
        self.room -= 1
        return target.provider

    async def settle(self, hold, input_tokens, output_tokens):
        self.settled.append((hold, input_tokens, output_tokens))


@pytest.fixture
def clock(monkeypatch):
    """Time passes only while the code sleeps."""
    clock = SimpleNamespace(now=0, waits=[])

    async def sleep(seconds):
        clock.waits.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(attempts, "sleep", sleep)
    monkeypatch.setattr(attempts.time, "monotonic", lambda: clock.now)
    return clock


async def ask(*providers, budgets=None, window=60):
    names = [f"p{i}" for i in range(len(providers))]
    record = RequestRecord(request_id="r")
    state = SimpleNamespace(
        adapters=dict(zip(names, providers, strict=True)),
        budgets=budgets or Budgets(),
        settings=SimpleNamespace(max_retries=2, retry_window_seconds=window),
    )
    targets = [
        ModelAlias(provider=name, provider_model=f"model-{name}", max_output_tokens=1)
        for name in names
    ]
    try:
        result = await ask_providers(complete, state, None, targets, BODY, record)
    except (ProviderError, GatewayError) as error:
        result = error
    return result, record


async def test_a_short_failure_is_tried_again(clock):
    provider = Provider(failed(), failed(), OK)
    result, record = await ask(provider)
    assert result == OK
    assert (record.retry_count, record.fell_back) == (2, False)
    assert [a.error_code for a in record.attempts] == ["provider_error", "provider_error", None]
    assert (record.prompt_tokens, record.completion_tokens) == (1, 2)


async def test_then_the_next_provider_gets_its_own_model_name(clock):
    first, second = Provider(failed(), failed(), failed()), Provider(OK)
    result, record = await ask(first, second)
    assert result == OK
    assert (record.provider, record.provider_model) == ("p1", "model-p1")
    assert (record.retry_count, record.fell_back) == (2, True)
    assert second.bodies[0]["model"] == "model-p1"


@pytest.mark.parametrize(
    "error",
    [
        failed(ErrorKind.TIMEOUT),
        failed(ErrorKind.AUTH_FAILED),
        failed(ErrorKind.MODEL_MISSING),
        failed(ErrorKind.RATE_LIMITED, retry_after=30),
    ],
    ids=["timeout", "wrong-key", "no-such-model", "long-rate-limit"],
)
async def test_a_longer_problem_switches_at_once(clock, error):
    first = Provider(error)
    result, _ = await ask(first, Provider(OK))
    assert (result, len(first.bodies), clock.waits) == (OK, 1, [])


@pytest.mark.parametrize("kind", [ErrorKind.INVALID_REQUEST, ErrorKind.OVERLOADED])
async def test_what_another_provider_cannot_fix_stops_at_once(clock, kind):
    second = Provider(OK)
    result, _ = await ask(Provider(failed(kind)), second)
    assert (result.kind, second.bodies) == (kind, [])


async def test_when_all_fail_the_last_error_is_reported(clock):
    result, record = await ask(
        Provider(failed(ErrorKind.TIMEOUT)), Provider(failed(ErrorKind.AUTH_FAILED))
    )
    assert result.kind is ErrorKind.AUTH_FAILED
    assert len(record.attempts) == 2


async def test_a_fallback_that_calls_it_invalid_does_not_blame_the_client(clock):
    result, _ = await ask(
        Provider(failed(ErrorKind.TIMEOUT)), Provider(failed(ErrorKind.INVALID_REQUEST))
    )
    assert result.kind is ErrorKind.TIMEOUT


async def test_every_attempt_has_its_own_hold(clock):
    budgets = Budgets()
    await ask(
        Provider(failed(may_have_cost=True), failed(ErrorKind.AUTH_FAILED)),
        Provider(OK),
        budgets=budgets,
    )
    assert budgets.settled == [("p0", None, None), ("p0", 0, 0), ("p1", 1, 2)]


async def test_no_room_in_the_budget(clock):
    provider = Provider(OK)
    result, record = await ask(provider, budgets=Budgets(room=0))
    assert result is NO_ROOM
    assert (provider.bodies, record.attempts) == ([], [])

    # Later on, the provider's failure is the real reason.
    provider = Provider(failed(may_have_cost=True), OK)
    result, _ = await ask(provider, budgets=Budgets(room=1))
    assert result.kind is ErrorKind.FAILED
    assert len(provider.bodies) == 1


async def test_no_new_try_starts_after_the_window(clock):
    class Slow(Provider):
        async def chat_completion(self, body):
            clock.now += 40
            return await super().chat_completion(body)

    providers = [Slow(failed(ErrorKind.TIMEOUT)) for _ in range(2)]
    never = Provider(OK)
    result, _ = await ask(*providers, never, window=60)
    assert (result.kind, never.bodies) == (ErrorKind.TIMEOUT, [])


def test_the_wait_doubles_and_is_random():
    def longest(retries):
        return max(wait_before_retry(failed(), retries, max_retries=9) for _ in range(2000))

    assert 0.2 < longest(0) <= 0.25
    assert 0.4 < longest(1) <= 0.5
    assert 1.6 < longest(8) <= 2  # it stops growing


def test_a_short_wish_of_the_provider_is_respected():
    waits = [
        wait_before_retry(failed(ErrorKind.RATE_LIMITED, retry_after=1), 0, 2) for _ in range(200)
    ]
    assert min(waits) >= 1
    assert max(waits) <= 1.25
