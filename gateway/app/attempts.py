"""Gets one reply, even when a provider fails: first by trying again, then by switching.

A short problem, such as an error 500, is tried again on the same provider. A longer one,
such as a timeout or a wrong key, goes straight to the next provider in the alias's list. So
does a request that is too large for the provider, because another one may take more text.
A request that the provider calls invalid is the client's to fix, so it does neither.
A provider that is paused for failing too often is skipped.

Each attempt is a separate provider call, so each one gets its own hold on the budget.
"""

import random
import time
from asyncio import sleep
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from starlette.datastructures import State

from app.breaker import Breaker
from app.budget import Budgets, Hold
from app.catalog import ModelAlias
from app.errors import PROVIDER_ERRORS, GatewayError
from app.keys import ApiKey
from app.providers.base import ErrorKind, ProviderError
from app.request_log import Attempt, RequestRecord
from app.schemas import ChatCompletionRequest

# Not TIMEOUT: the client has waited long enough already, so the next provider gets its chance.
WORTH_RETRYING = {ErrorKind.FAILED, ErrorKind.UNREACHABLE, ErrorKind.RATE_LIMITED}
FIRST_BACKOFF_SECONDS = 0.25
LONGEST_WAIT_SECONDS = 2


def wait_before_retry(error: ProviderError, retries: int, max_retries: int) -> float | None:
    """Seconds to wait before trying the same provider again. None means don't.

    The wait doubles each time, to give the provider room. It is random, so that many
    requests that failed together don't all come back together.
    """
    if error.kind not in WORTH_RETRYING or retries >= max_retries:
        return None
    if error.retry_after is not None:
        if error.retry_after > LONGEST_WAIT_SECONDS:
            return None
        return error.retry_after + random.uniform(0, FIRST_BACKOFF_SECONDS)
    return random.uniform(0, min(FIRST_BACKOFF_SECONDS * 2**retries, LONGEST_WAIT_SECONDS))


def nobody_was_asked(failure: ProviderError | None) -> bool:
    return failure is None or failure.kind is ErrorKind.PAUSED


async def ask_providers[Reply](
    ask_once: Callable[..., Awaitable[Reply]],
    state: State,
    key: ApiKey,
    targets: list[ModelAlias],
    body: ChatCompletionRequest,
    record: RequestRecord,
) -> Reply:
    """Return the first good reply, or raise the error that best explains the failure.

    ask_once is complete, or start_stream for a reply that arrives in pieces.
    """
    give_up_at = time.monotonic() + state.settings.retry_window_seconds
    failure: ProviderError | None = None

    for target in targets:
        record.fell_back = target is not targets[0]
        retries = 0
        while True:
            try:
                return await ask_once(state, key, target, body, record)
            except GatewayError:
                # The budget has no room. That explains a first attempt, but not a later one.
                if nobody_was_asked(failure):
                    raise
                break
            except ProviderError as error:
                if error.kind is ErrorKind.OVERLOADED:
                    raise  # every provider shares our connections, so switching won't help
                if error.kind is ErrorKind.INVALID_REQUEST:
                    if not record.fell_back or nobody_was_asked(failure):
                        raise
                    break  # an earlier provider had accepted it, so keep that one's error
                if error.kind is ErrorKind.PAUSED and failure is not None:
                    break  # an earlier error says more
                failure = error

            wait = wait_before_retry(failure, retries, state.settings.max_retries)
            if wait is None or time.monotonic() + wait > give_up_at:
                break
            if state.breakers[target.provider].seconds_left > wait:
                break  # this failure was one too many
            await sleep(wait)
            retries += 1
            record.retry_count += 1

        if time.monotonic() > give_up_at:
            break

    raise failure


@dataclass
class Call:
    """One call to one provider.

    It has a hold on the budget and a row in request_attempts, and its result decides
    whether the provider is paused.
    """

    budgets: Budgets
    breaker: Breaker
    hold: Hold | None
    record: RequestRecord
    attempt: Attempt
    started: float

    @classmethod
    async def begin(
        cls,
        state: State,
        key: ApiKey,
        target: ModelAlias,
        provider_body: dict[str, Any],
        record: RequestRecord,
    ) -> "Call":
        breaker = state.breakers[target.provider]
        await breaker.check()  # first, so a paused provider costs no database query
        hold = await state.budgets.hold(key, target, provider_body)
        try:
            await breaker.start()  # last, so a request without budget can't use up the test
        except ProviderError:
            await state.budgets.settle(hold, 0, 0)
            raise
        record.provider = target.provider
        record.provider_model = target.provider_model
        attempt = Attempt(target.provider, target.provider_model)
        record.attempts.append(attempt)
        return cls(state.budgets, breaker, hold, record, attempt, time.perf_counter())

    async def succeed(self, reply: dict[str, Any]) -> None:
        """The reply is anything with OpenAI's usage field."""
        await self.breaker.succeeded()
        self.record.set_usage(reply)
        await self._end(self.record.prompt_tokens, self.record.completion_tokens)

    async def fail(self, error: ProviderError, may_have_cost: bool = False) -> None:
        await self.breaker.failed(error.kind)
        _, _, self.attempt.error_code = PROVIDER_ERRORS[error.kind]
        tokens = None if error.may_have_cost or may_have_cost else 0
        await self._end(tokens, tokens)

    async def abandon(self) -> None:
        """The client left. That is no fault of the provider, so it isn't logged as one."""
        await self._end(None, None)

    async def _end(self, input_tokens: int | None, output_tokens: int | None) -> None:
        self.attempt.latency_ms = round((time.perf_counter() - self.started) * 1000)
        await self.budgets.settle(self.hold, input_tokens, output_tokens)


async def complete(
    state: State,
    key: ApiKey,
    target: ModelAlias,
    body: ChatCompletionRequest,
    record: RequestRecord,
) -> dict[str, Any]:
    """Call one provider once, and wait for the whole reply."""
    provider_body = body.to_provider_body(target.provider_model)
    call = await Call.begin(state, key, target, provider_body, record)
    try:
        completion = await state.adapters[target.provider].chat_completion(provider_body)
    except ProviderError as error:
        await call.fail(error)
        raise
    await call.succeed(completion)
    return completion
