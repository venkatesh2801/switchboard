"""Stops sending requests to a provider that keeps failing.

Without this, every request to a dead provider first waits for its retries or its timeout.
After a number of failures in a row, the provider is paused and its requests go straight
to the next one in the list. When the pause is over, one request may test the provider: if
it answers, everybody may use it again, and if it fails, the next pause begins.

Several gateways act as one, because they keep the count and the pause in Redis. Each has a
copy, renews it when a request comes, and writes only when a provider fails or recovers. So
requests to a healthy provider hardly ever wait for Redis. Without Redis, each gateway
decides alone, from its own copy.
"""

import logging
import time
from collections.abc import Awaitable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.providers.base import ErrorKind, ProviderError

logger = logging.getLogger("switchboard")

# The provider is broken. The other kinds show that it still answers, such as a rate limit.
BROKEN = {ErrorKind.FAILED, ErrorKind.TIMEOUT, ErrorKind.UNREACHABLE}
RENEW_SECONDS = 0.1

# Each failing provider has one entry with two fields: its failures in a row, and when its pause
# ends, in milliseconds of Redis's own clock, so that gateways with different clocks agree.
# The entry has no expiry, because Redis may drop entries that have one when it is full.
START = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local function pause(milliseconds)
    redis.call('HSET', KEYS[1], 'ends', now + milliseconds)
end
local function state()
    local failures, ends = unpack(redis.call('HMGET', KEYS[1], 'failures', 'ends'))
    return {tonumber(failures or 0), ends and math.max(ends - now, 0)}
end
"""
READ = f"{START} return state()"
ADD_FAILURE = f"""{START}
if redis.call('HINCRBY', KEYS[1], 'failures', 1) >= tonumber(ARGV[1]) then
    pause(ARGV[2])
end
return state()
"""
# Only one request finds a pause that is over. It is the test, and the others stay paused.
TAKE_TEST = f"""{START}
local before = state()
if before[2] == 0 then
    pause(ARGV[1])
end
return before
"""
GIVE_TEST_BACK = f"{START} pause(0)"

# The failures in a row, and the seconds left of the pause. None means it isn't paused.
State = tuple[int, float | None]


class SharedState:
    """What all gateways know about the providers."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._read = redis.register_script(READ)
        self._add_failure = redis.register_script(ADD_FAILURE)
        self._take_test = redis.register_script(TAKE_TEST)
        self._give_test_back = redis.register_script(GIVE_TEST_BACK)

    async def read(self, provider: str) -> State:
        return _state(await self._read(keys=[_entry(provider)]))

    async def add_failure(self, provider: str, max_failures: int, pause: float) -> State:
        args = [max_failures, round(pause * 1000)]
        return _state(await self._add_failure(keys=[_entry(provider)], args=args))

    async def take_test(self, provider: str, pause: float) -> State:
        """The state just before. This request is the test if 0 seconds were left."""
        args = [round(pause * 1000)]
        return _state(await self._take_test(keys=[_entry(provider)], args=args))

    async def give_test_back(self, provider: str) -> None:
        await self._give_test_back(keys=[_entry(provider)])

    async def end_pause(self, provider: str) -> None:
        await self._redis.hdel(_entry(provider), "ends")

    async def forget(self, provider: str) -> None:
        await self._redis.delete(_entry(provider))


def _entry(provider: str) -> str:
    return f"breaker:{provider}"


def _state(reply: list[int]) -> State:
    failures, left = reply
    return failures, None if left is None else left / 1000


class Breaker:
    """Each step changes this gateway's copy first, and only then waits for Redis.

    So no other request of this gateway can come in between a check and a change.
    """

    def __init__(
        self,
        provider: str,
        max_failures: int,
        pause_seconds: float,
        shared: SharedState | None = None,
    ) -> None:
        self._provider = provider
        self._max_failures = max_failures  # 0 means never pause
        self._pause = pause_seconds
        self._shared = shared if max_failures else None
        self._paused_until: float | None = None
        self._changes = 0
        self._renew_at = 0.0
        self.failures = 0  # in a row

    @property
    def status(self) -> str:
        if self._paused_until is None:
            return "ok"
        return "paused" if self.seconds_left else "testing"  # the next request is the test

    @property
    def seconds_left(self) -> float:
        """How long the pause still lasts. 0 means the provider may be asked."""
        if self._paused_until is None:
            return 0
        return max(self._paused_until - time.monotonic(), 0)

    async def renew(self) -> None:
        """Learn what other gateways found, unless this copy is still fresh."""
        if self._shared and time.monotonic() >= self._renew_at:
            self._renew_at = time.monotonic() + RENEW_SECONDS
            await self._learn(self._shared.read(self._provider))

    async def check(self) -> None:
        await self.renew()
        self._refuse_if_paused()

    async def start(self) -> None:
        """Call this right before asking the provider."""
        self._refuse_if_paused()
        if self._paused_until is None:
            return
        # This request wants to be the test. The others stay paused until its result is known.
        # If it never reports one, the time limit lets another request try.
        self._pause_for(self._pause)
        if self._shared:
            state = await self._ask(self._shared.take_test(self._provider, self._pause))
            if state and state[1] != 0:  # another gateway is testing, or has just finished
                self._set(*state)
                self._refuse_if_paused()

    async def answers(self) -> None:
        """The provider is there, but the reply is not finished or not a good one."""
        if self._paused_until is not None:
            self._set(self.failures, None)
            if self._shared:
                await self._ask(self._shared.end_pause(self._provider))

    async def succeeded(self) -> None:
        if self.failures or self._paused_until is not None:
            self._set(0, None)
            if self._shared:
                await self._ask(self._shared.forget(self._provider))

    async def failed(self, kind: ErrorKind) -> None:
        if kind is ErrorKind.OVERLOADED:  # our own fault, so the provider was never tested
            if self._paused_until is not None:
                self._pause_for(0)
                if self._shared:
                    await self._ask(self._shared.give_test_back(self._provider))
        elif kind not in BROKEN:
            await self.answers()
        else:
            self.failures += 1
            self._changes += 1
            if self._max_failures and self.failures >= self._max_failures:
                self._pause_for(self._pause)
            if self._shared:
                limits = (self._max_failures, self._pause)
                await self._learn(self._shared.add_failure(self._provider, *limits))

    def _refuse_if_paused(self) -> None:
        if left := self.seconds_left:
            raise ProviderError(
                ErrorKind.PAUSED,
                f"The provider {self._provider!r} keeps failing, so it is paused",
                retry_after=left,
            )

    def _pause_for(self, seconds: float) -> None:
        self._set(self.failures, seconds)

    def _set(self, failures: int, seconds_left: float | None) -> None:
        if seconds_left is not None and self._paused_until is None:
            logger.warning(
                "Provider %s failed %d times in a row, so it is paused", self._provider, failures
            )
        elif seconds_left is None and self._paused_until is not None:
            logger.info("Provider %s answers again", self._provider)
        self.failures = failures
        self._paused_until = None if seconds_left is None else time.monotonic() + seconds_left
        self._changes += 1

    async def _learn(self, question: Awaitable[State]) -> None:
        changes = self._changes
        state = await self._ask(question)
        if state and self._changes == changes:  # otherwise, what happened here is newer
            self._set(*state)

    async def _ask[Answer](self, question: Awaitable[Answer]) -> Answer | None:
        try:
            return await question
        except RedisError as exc:
            logger.warning("Without Redis, this gateway decides alone about pauses: %s", exc)
            return None
