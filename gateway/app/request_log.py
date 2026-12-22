"""Writes one request_logs row per chat request, and one request_attempts row per call.

This happens after the reply has gone out, so the client never waits for Postgres. The cost is
that a crash can lose the last few rows, so this table is not safe to enforce a budget from.
Prompts and replies are never stored.
"""

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import Database, DatabaseUnavailable

logger = logging.getLogger("switchboard")

LOGGED_PATH = "/v1/chat/completions"
MOST_ROWS = 500  # in one write
MOST_WAITING = 10_000  # a few megabytes
RETRY_SECONDS = 1
DRAIN_SECONDS = 10

# Many rows in one statement. A write that is tried again skips the rows that did arrive.
#
# The cost uses the newest price that had started. No price or no token count gives null,
# which means "unknown", not "free". A cache hit is free, and its tokens show what it saved.
INSERT = """
    INSERT INTO request_logs (
        request_id, created_at, api_key_id, requested_model, provider, provider_model, status_code,
        error_code, prompt_tokens, completion_tokens, latency_ms, cache_hit, retry_count,
        fell_back, first_token_ms, cost_usd
    )
    SELECT r.*, CASE WHEN cache_hit THEN 0 ELSE (
        SELECT (prompt_tokens * input_usd_per_mtok + completion_tokens * output_usd_per_mtok)
            / 1000000
        FROM model_prices AS p
        WHERE p.provider = r.provider AND p.provider_model = r.provider_model
            AND effective_from <= r.created_at
        ORDER BY effective_from DESC
        LIMIT 1
    ) END
    FROM jsonb_to_recordset($1::jsonb) AS r (
        request_id uuid, created_at timestamptz, api_key_id bigint, requested_model text,
        provider text, provider_model text, status_code smallint, error_code text,
        prompt_tokens integer, completion_tokens integer, latency_ms integer, cache_hit boolean,
        retry_count smallint, fell_back boolean, first_token_ms integer
    )
    ON CONFLICT (request_id) DO NOTHING
"""

INSERT_ATTEMPTS = """
    INSERT INTO request_attempts
        (request_id, attempt, created_at, provider, provider_model, error_code, latency_ms)
    SELECT request_id, number, created_at, a.provider, a.provider_model, a.error_code, a.latency_ms
    FROM jsonb_to_recordset($1::jsonb) AS r (
        request_id uuid, created_at timestamptz, attempts jsonb
    ),
    ROWS FROM (jsonb_to_recordset(attempts) AS (
        provider text, provider_model text, error_code text, latency_ms integer
    )) WITH ORDINALITY AS a (provider, provider_model, error_code, latency_ms, number)
    ON CONFLICT DO NOTHING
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
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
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
    """Needs only one database connection, however busy the gateway is.

    While one write is on its way, new rows collect, and the next write takes them all.
    """

    def __init__(self, db: Database) -> None:
        self._db = db
        self._waiting: list[RequestRecord] = []
        self._task: asyncio.Task[None] | None = None

    def write_soon(self, record: RequestRecord) -> None:
        if len(self._waiting) >= MOST_WAITING:
            logger.error("Lost the log of request %s: too many are waiting", record.request_id)
            return
        self._waiting.append(record)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._write_all())

    async def _write_all(self) -> None:
        while self._waiting:
            records = self._waiting[:MOST_ROWS]
            try:
                await self._write(records)
            except DatabaseUnavailable as exc:
                logger.error("Could not write the request log, will try again: %s", exc)
                await asyncio.sleep(RETRY_SECONDS)
                continue
            except Exception:
                logger.exception("Could not write %d log rows at once", len(records))
                # Perhaps Postgres refuses one of them. That must not take the others with it.
                for record in records:
                    try:
                        await self._write([record])
                    except Exception:
                        logger.exception("Lost the log of request %s", record.request_id)
            del self._waiting[: len(records)]

    async def _write(self, records: list[RequestRecord]) -> None:
        rows = json.dumps([asdict(record) for record in records], default=str)
        await self._db.execute(INSERT, rows)
        if any(record.attempts for record in records):
            await self._db.execute(INSERT_ATTEMPTS, rows)

    async def drain(self) -> None:
        """Finish the waiting writes at shutdown."""
        if self._task:
            await asyncio.wait([self._task], timeout=DRAIN_SECONDS)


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
