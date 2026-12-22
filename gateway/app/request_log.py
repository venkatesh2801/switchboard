"""Writes one request_logs row per chat request, and one request_attempts row per call, after the reply has gone out.

The client never waits for Postgres. The cost is that a crash can lose the last few rows,
so this table is not safe to enforce a budget from. Prompts and replies are never stored.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import Database

logger = logging.getLogger("switchboard")

LOGGED_PATH = "/v1/chat/completions"
DRAIN_SECONDS = 10

# The cost uses the newest price that has started. No price or no token count gives null,
# which means "unknown", not "free". A cache hit is free, and its tokens show what it saved.
INSERT = """
    INSERT INTO request_logs (
        request_id, api_key_id, requested_model, provider, provider_model, status_code,
        error_code, prompt_tokens, completion_tokens, latency_ms, cache_hit, retry_count,
        fell_back, first_token_ms, cost_usd
    ) VALUES (
        $1, $2, $3, $4::text, $5::text, $6, $7, $8::integer, $9::integer, $10, $11::boolean, $12,
        $13, $14,
        CASE WHEN $11::boolean THEN 0 ELSE (
            SELECT ($8::integer * input_usd_per_mtok + $9::integer * output_usd_per_mtok) / 1000000
            FROM model_prices
            WHERE provider = $4::text AND provider_model = $5::text AND effective_from <= now()
            ORDER BY effective_from DESC
            LIMIT 1
        ) END
    )
"""

INSERT_ATTEMPTS = """
    INSERT INTO request_attempts
        (request_id, provider, provider_model, error_code, latency_ms, attempt)
    SELECT $1, * FROM unnest($2::text[], $3::text[], $4::text[], $5::integer[]) WITH ORDINALITY
"""


@dataclass
class Attempt:
    """One call to a provider."""

    provider: str
    provider_model: str
    error_code: str | None = None
    latency_ms: int = 0


@dataclass
class RequestRecord:
    """What is known about a request so far. Each step fills in its part."""

    request_id: str
    api_key_id: int | None = None
    requested_model: str | None = None
    provider: str | None = None
    provider_model: str | None = None
    error_code: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cache_hit: bool = False
    retry_count: int = 0
    fell_back: bool = False
    first_token_ms: int | None = None  # only for a streamed reply from a provider
    started: float = field(default_factory=time.perf_counter)
    attempts: list[Attempt] = field(default_factory=list)
    status_code: int = 500
    latency_ms: int = 0

    def set_requested_model(self, model: str) -> None:
        # Clients can send anything here. Postgres rejects some characters, such as NUL.
        self.requested_model = "".join(c for c in model[:200] if c.isprintable())

    def set_usage(self, completion: dict[str, Any]) -> None:
        usage = completion.get("usage")
        if isinstance(usage, dict):
            self.prompt_tokens = _count(usage.get("prompt_tokens"))
            self.completion_tokens = _count(usage.get("completion_tokens"))


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**31 else None


class RequestLogWriter:
    def __init__(self, db: Database) -> None:
        self._db = db
        # asyncio keeps only a weak reference to a task, so hold them here until they finish.
        self._tasks: set[asyncio.Task[None]] = set()

    def write_soon(self, record: RequestRecord) -> None:
        task = asyncio.create_task(self._write(record))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _write(self, record: RequestRecord) -> None:
        try:
            await self._db.execute(
                INSERT,
                record.request_id,
                record.api_key_id,
                record.requested_model,
                record.provider,
                record.provider_model,
                record.status_code,
                record.error_code,
                record.prompt_tokens,
                record.completion_tokens,
                record.latency_ms,
                record.cache_hit,
                record.retry_count,
                record.fell_back,
                record.first_token_ms,
            )
            if record.attempts:
                await self._db.execute(
                    INSERT_ATTEMPTS,
                    record.request_id,
                    [attempt.provider for attempt in record.attempts],
                    [attempt.provider_model for attempt in record.attempts],
                    [attempt.error_code for attempt in record.attempts],
                    [attempt.latency_ms for attempt in record.attempts],
                )
        except Exception:
            # The client already has its reply, so there is nobody to tell but the server log.
            logger.exception("Could not write the request log")

    async def drain(self) -> None:
        """Finish the waiting writes at shutdown."""
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=DRAIN_SECONDS)


def is_logged(scope: Scope) -> bool:
    return scope["type"] == "http" and scope["path"] == LOGGED_PATH and scope["method"] == "POST"


class RequestLogMiddleware:
    """Must run inside RequestIdMiddleware, which supplies the id."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        record = RequestRecord(request_id=scope["state"]["request_id"])
        scope["state"]["record"] = record

        async def send_and_note_status(message: Message) -> None:
            if message["type"] == "http.response.start":
                record.status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note_status)
        except Exception:
            # The 500 reply is made further out, so it never passes through here.
            record.status_code = 500
            record.error_code = "internal_error"
            raise
        finally:
            if is_logged(scope):
                record.latency_ms = round((time.perf_counter() - record.started) * 1000)
                scope["app"].state.request_log.write_soon(record)
