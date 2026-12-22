"""Limits how many chat requests each API key may make in any 60 seconds.

Checking the count and adding to it must be one step. If they were two, ten requests
arriving together could all read 19 and all pass a limit of 20. Redis runs a Lua script
from start to end with nothing in between, so the script below is that one step, even with
several gateways sharing one Redis.
"""

import math
from dataclasses import dataclass

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.errors import API_ERROR, GatewayError

WINDOW_SECONDS = 60

# Each key has a sorted set with one entry per accepted request, scored by its time.
# Refused requests are not added, so a client that keeps trying is not locked out for ever.
# The time comes from Redis, so gateways with different clocks still agree.
SLIDING_WINDOW = """
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local request_id = ARGV[3]

local time = redis.call('TIME')
local now = time[1] * 1000000 + time[2]

redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local used = redis.call('ZCARD', KEYS[1])

-- The same request again: the first answer was lost on the way back. Don't count it twice.
if redis.call('ZSCORE', KEYS[1], request_id) then
    return {1, math.max(limit - used, 0), 0}
end

if used < limit then
    redis.call('ZADD', KEYS[1], now, request_id)
    redis.call('PEXPIRE', KEYS[1], math.ceil(window / 1000))
    return {1, limit - used - 1, 0}
end

-- A place frees up when enough old entries leave. That is normally the oldest one, but
-- after the limit is lowered there can be more entries than the limit.
local blocker = redis.call('ZRANGE', KEYS[1], used - limit, used - limit, 'WITHSCORES')
return {0, 0, tonumber(blocker[2]) + window - now}
"""


@dataclass
class Decision:
    allowed: bool
    remaining: int
    retry_after_seconds: float


class RateLimiter:
    def __init__(self, redis: Redis, window_seconds: float = WINDOW_SECONDS) -> None:
        self._script = redis.register_script(SLIDING_WINDOW)
        self._window = int(window_seconds * 1_000_000)

    async def check(self, key_id: int, limit: int, request_id: str) -> Decision:
        """Count this request against the key's limit, unless the limit is already reached."""
        allowed, remaining, wait = await self._script(
            keys=[f"rate:{key_id}"], args=[limit, self._window, request_id]
        )
        return Decision(bool(allowed), remaining, wait / 1_000_000)


async def enforce_rate_limit(request: Request) -> None:
    """Runs after require_api_key. A key without a limit never touches Redis."""
    key = request.state.api_key
    if key.requests_per_minute is None:
        return

    try:
        decision = await request.app.state.rate_limiter.check(
            key.id, key.requests_per_minute, request.state.request_id
        )
    except RedisError as exc:
        # Letting it through would silently drop a limit that somebody set on purpose.
        raise GatewayError(
            503, "The gateway can't check the rate limit", API_ERROR, "rate_limiter_unavailable"
        ) from exc

    headers = request.state.response_headers
    headers["x-ratelimit-limit-requests"] = str(key.requests_per_minute)
    headers["x-ratelimit-remaining-requests"] = str(decision.remaining)
    if not decision.allowed:
        seconds = math.ceil(decision.retry_after_seconds)
        headers["retry-after"] = str(seconds)
        raise GatewayError(
            429,
            f"This key allows {key.requests_per_minute} requests a minute. "
            f"Try again in {seconds} s",
            "rate_limit_error",
            "rate_limit_exceeded",
        )
