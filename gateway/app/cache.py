"""Saves replies in Redis, so a repeated question is answered without calling the provider.

Two requests are the same if they come from the same API key and ask the same provider
model with the same body. Every field counts, including ones the gateway doesn't know,
because any of them could change the reply. Keys never share replies: a hit would tell one
client what another has asked.

The cache only saves time and money, so when Redis is down requests go on without it.
"""

import hashlib
import json
import logging
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.catalog import ModelAlias

logger = logging.getLogger("switchboard")

# How a reply is delivered doesn't change what it says.
DELIVERY_FIELDS = {"stream", "stream_options"}
COMPLETE = {"stop", "tool_calls", "function_call"}


def cache_key(api_key_id: int, alias: ModelAlias, body: dict[str, Any]) -> str:
    question = {name: value for name, value in body.items() if name not in DELIVERY_FIELDS}
    # Sorted, so the order in which a client writes its fields doesn't matter.
    text = json.dumps([api_key_id, alias.provider, alias.provider_model, question], sort_keys=True)
    return f"cache:v1:{hashlib.sha256(text.encode()).hexdigest()}"


def is_complete(completion: dict[str, Any]) -> bool:
    """False for a reply that was cut short or blocked. Asking again may do better."""
    choices = completion.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    return all(isinstance(c, dict) and c.get("finish_reason") in COMPLETE for c in choices)


class ResponseCache:
    def __init__(self, redis: Redis, ttl_seconds: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    @property
    def enabled(self) -> bool:
        return self._ttl > 0

    async def get(self, key: str) -> dict[str, Any] | None:
        try:
            saved = await self._redis.get(key)
        except RedisError as exc:
            logger.warning("Could not read the cache: %s", exc)
            return None
        return json.loads(saved) if saved else None

    async def put(self, key: str, completion: dict[str, Any]) -> None:
        if not is_complete(completion):
            return
        try:
            await self._redis.set(key, json.dumps(completion), ex=self._ttl)
        except RedisError as exc:
            logger.warning("Could not write the cache: %s", exc)
