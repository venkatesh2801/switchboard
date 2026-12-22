"""Gets one reply, even when a provider fails: first by trying again, then by switching.

A short problem, such as an error 500, is tried again on the same provider. A longer one,
such as a timeout or a wrong key, goes straight to the next provider in the alias's list.
A request that the provider calls invalid is the client's to fix, so it does neither.

Each attempt is a separate provider call, so each one gets its own hold on the budget.
"""

import random
import time
from asyncio import sleep
from typing import Any

from starlette.datastructures import State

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


async def ask_providers(
    state: State,
    key: ApiKey,
    targets: list[ModelAlias],
    body: ChatCompletionRequest,
    record: RequestRecord,
) -> dict[str, Any]:
    """Return the first good reply, or raise the error that best explains the failure."""
    give_up_at = time.monotonic() + state.settings.retry_window_seconds
    failure: ProviderError | None = None

    for target in targets:
        record.fell_back = target is not targets[0]
        retries = 0
        while True:
            try:
                return await _attempt(state, key, target, body, record)
            except GatewayError:
                # The budget has no room. That explains a first attempt, but not a later one.
                if failure is None:
                    raise
                break
            except ProviderError as error:
                if error.kind is ErrorKind.OVERLOADED:
                    raise  # every provider shares our connections, so switching won't help
                if error.kind is ErrorKind.INVALID_REQUEST:
                    if not record.fell_back:
                        raise
                    break  # the first provider had accepted it, so keep that one's error
                failure = error

            wait = wait_before_retry(failure, retries, state.settings.max_retries)
            if wait is None or time.monotonic() + wait > give_up_at:
                break
            await sleep(wait)
            retries += 1
            record.retry_count += 1

        if time.monotonic() > give_up_at:
            break

    raise failure


async def _attempt(
    state: State,
    key: ApiKey,
    target: ModelAlias,
    body: ChatCompletionRequest,
    record: RequestRecord,
) -> dict[str, Any]:
    """Call one provider once, inside the key's budget."""
    provider_body = body.to_provider_body(target.provider_model)
    hold = await state.budgets.hold(key, target, provider_body)

    record.provider = target.provider
    record.provider_model = target.provider_model
    attempt = Attempt(target.provider, target.provider_model)
    record.attempts.append(attempt)
    started = time.perf_counter()
    try:
        completion = await state.adapters[target.provider].chat_completion(provider_body)
    except ProviderError as error:
        _, _, attempt.error_code = PROVIDER_ERRORS[error.kind]
        tokens = None if error.may_have_cost else 0
        await state.budgets.settle(hold, tokens, tokens)
        raise
    finally:
        attempt.latency_ms = round((time.perf_counter() - started) * 1000)

    record.set_usage(completion)
    await state.budgets.settle(hold, record.prompt_tokens, record.completion_tokens)
    return completion
