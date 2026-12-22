"""Counters for Prometheus, kept in memory. They start again at 0 when the gateway restarts.

Prometheus expects that and works with the differences. The dashboard reads the database
instead, so its numbers survive a restart.

Every label has a small, fixed set of values. A client can send any text as a model name, and
a separate counter for each of them would fill the memory, so unknown names are not used.
"""

import asyncio
from collections.abc import Mapping

from prometheus_client import Counter, Gauge, Histogram, disable_created_metrics
from starlette.types import ASGIApp, Receive, Scope, Send

from app.breaker import Breaker
from app.request_log import RequestRecord, is_logged

disable_created_metrics()  # it would add a second line for every counter

SECONDS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 20, 30, 60, 120, 300)

IN_PROGRESS = Gauge("switchboard_requests_in_progress", "Chat requests being answered right now")
REQUESTS = Counter(
    "switchboard_requests",
    "Chat requests by result: ok, cached, or an error code",
    ["model", "provider", "result"],
)
REPLY_SECONDS = Histogram(
    "switchboard_reply_seconds",
    "Time until the whole reply was sent, only for replies that a provider finished",
    ["model", "provider"],
    buckets=SECONDS,
)
FIRST_TOKEN_SECONDS = Histogram(
    "switchboard_first_token_seconds",
    "Time until a provider's first words, only for streamed replies",
    ["model", "provider"],
    buckets=SECONDS,
)
TOKENS = Counter(
    "switchboard_tokens",
    "Tokens the providers counted, by direction: input or output",
    ["model", "provider", "direction"],
)
PROVIDER_CALLS = Counter(
    "switchboard_provider_calls",
    "Calls to providers by result, also those that a retry or a fallback made good",
    ["provider", "result"],
)
PROVIDER_PAUSED = Gauge(
    "switchboard_provider_paused",
    "1 from the moment a failing provider is paused until it answers again, otherwise 0",
    ["provider"],
)


class MetricsMiddleware:
    """Must run outside RequestLogMiddleware, which fills in the record."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_logged(scope):
            await self.app(scope, receive, send)
            return
        try:
            with IN_PROGRESS.track_inprogress():
                await self.app(scope, receive, send)
        finally:
            count_request(scope["state"]["record"])


def count_request(record: RequestRecord) -> None:
    for attempt in record.attempts:
        PROVIDER_CALLS.labels(attempt.provider, attempt.error_code or "ok").inc()

    # There is a provider only if the model name is one of ours.
    model = record.requested_model if record.provider else "none"
    labels = (model, record.provider or "none")
    REQUESTS.labels(*labels, result_of(record)).inc()
    if record.cache_hit:
        return  # it took no time and no tokens from the provider
    TOKENS.labels(*labels, "input").inc(record.prompt_tokens or 0)
    TOKENS.labels(*labels, "output").inc(record.completion_tokens or 0)
    if record.first_token_ms is not None:
        FIRST_TOKEN_SECONDS.labels(*labels).observe(record.first_token_ms / 1000)
    if record.error_code is None:
        REPLY_SECONDS.labels(*labels).observe(record.latency_ms / 1000)


def result_of(record: RequestRecord) -> str:
    if record.cache_hit:
        return "cached"
    if record.error_code is None:
        return "ok"
    # A provider can invent its own error codes. The attempt has our name for it.
    ours = record.attempts[-1].error_code if record.attempts else None
    return ours or record.error_code


async def note_pauses(breakers: Mapping[str, Breaker]) -> None:
    await asyncio.gather(*(breaker.renew() for breaker in breakers.values()))
    for name, breaker in breakers.items():
        PROVIDER_PAUSED.labels(name).set(breaker.status != "ok")
