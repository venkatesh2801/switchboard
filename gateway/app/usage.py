"""Sums up the request logs for the dashboard.

An error is a request that did not get its reply, whoever was at fault. A client that left
early is not counted as one.

Latency only covers replies that a provider finished. Cached replies take a few milliseconds
and refused requests even less, so they would make a slow provider look fast.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

import asyncpg

from app.db import Database
from app.errors import INVALID, GatewayError


class Period(StrEnum):
    DAY = "24h"
    WEEK = "7d"
    MONTH = "30d"
    QUARTER = "90d"


# How long one step on the time axis is, and how many steps there are.
STEPS = {
    Period.DAY: ("hour", 24),
    Period.WEEK: ("day", 7),
    Period.MONTH: ("day", 30),
    Period.QUARTER: ("day", 90),
}

FAILED = "error_code IS NOT NULL AND error_code <> 'client_disconnected'"

METRICS = f"""
    count(l.id) AS requests,
    count(l.id) FILTER (WHERE {FAILED}) AS errors,
    count(l.id) FILTER (WHERE cache_hit) AS cache_hits,
    count(l.id) FILTER (WHERE fell_back AND error_code IS NULL) AS rescued,
    coalesce(sum(prompt_tokens) FILTER (WHERE NOT cache_hit), 0) AS input_tokens,
    coalesce(sum(completion_tokens) FILTER (WHERE NOT cache_hit), 0) AS output_tokens,
    coalesce(sum(cost_usd), 0) AS cost_usd,
    percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY latency_ms)
        FILTER (WHERE error_code IS NULL AND NOT cache_hit) AS latency_ms
"""

# The first step of the period, in the viewer's time zone. The current step is the last one.
SINCE = """
    SELECT (
        date_trunc($1::text, now() AT TIME ZONE $2::text)
        - ($3::int - 1) * ('1 ' || $1::text)::interval
    ) AT TIME ZONE $2::text AS since
"""

TOTALS = f"SELECT {METRICS} FROM request_logs l WHERE created_at >= $1"

# Every step gets a row, also when nothing happened in it.
OVER_TIME = f"""
    SELECT start, {METRICS}
    FROM generate_series(
        $1::timestamptz AT TIME ZONE $2::text,
        now() AT TIME ZONE $2::text,
        ('1 ' || $3::text)::interval
    ) AS start
    LEFT JOIN request_logs l
        ON created_at >= $1 AND date_trunc($3::text, created_at AT TIME ZONE $2::text) = start
    GROUP BY start ORDER BY start
"""

BY_KEY = f"""
    SELECT api_key_id AS key_id, k.name, {METRICS}
    FROM request_logs l LEFT JOIN api_keys k ON k.id = api_key_id
    WHERE l.created_at >= $1
    GROUP BY api_key_id, k.name ORDER BY requests DESC, key_id
"""

BY_MODEL = f"""
    SELECT requested_model AS model, {METRICS}
    FROM request_logs l WHERE created_at >= $1
    GROUP BY requested_model ORDER BY requests DESC, model
"""

# From the attempts, so a failure that a retry or a fallback hid still counts here.
BY_PROVIDER = """
    SELECT provider, count(*) AS calls, count(error_code) AS failed_calls,
        coalesce(max(cost_usd), 0) AS cost_usd,
        percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY latency_ms)
            FILTER (WHERE error_code IS NULL) AS latency_ms
    FROM request_attempts LEFT JOIN (
        SELECT provider, sum(cost_usd) AS cost_usd
        FROM request_logs WHERE created_at >= $1 GROUP BY provider
    ) AS costs USING (provider)
    WHERE created_at >= $1
    GROUP BY provider ORDER BY calls DESC, provider
"""

BY_ERROR = """
    SELECT error_code AS code, count(*) AS requests
    FROM request_logs WHERE created_at >= $1 AND error_code IS NOT NULL
    GROUP BY error_code ORDER BY requests DESC, code
"""

# Who answered whom. The provider is null for a cached reply and for an error.
ROUTES = f"""
    SELECT api_key_id AS key_id, provider, cache_hit, failed, count(*) AS requests
    FROM (
        SELECT api_key_id, cache_hit, coalesce({FAILED}, false) AS failed,
            CASE WHEN NOT cache_hit AND NOT coalesce({FAILED}, false) THEN provider END AS provider
        FROM request_logs WHERE created_at >= $1
    ) AS l
    GROUP BY api_key_id, provider, cache_hit, failed
    ORDER BY requests DESC, key_id, provider
"""


@dataclass
class Usage:
    since: datetime
    step: str
    totals: dict[str, Any]
    over_time: list[dict[str, Any]]
    by_key: list[dict[str, Any]]
    by_model: list[dict[str, Any]]
    by_provider: list[dict[str, Any]]
    by_error: list[dict[str, Any]]
    routes: list[dict[str, Any]]


async def read_usage(db: Database, period: Period, time_zone: str) -> Usage:
    step, count = STEPS[period]
    try:
        since = (await db.fetchrow(SINCE, step, time_zone, count))["since"]
    except asyncpg.InvalidParameterValueError as exc:
        raise GatewayError(
            400, f"Unknown time zone {time_zone!r}", INVALID, "invalid_request", "time_zone"
        ) from exc

    async def rows(query: str, *args: Any) -> list[dict[str, Any]]:
        return [dict(row) for row in await db.fetch(query, since, *args)]

    return Usage(
        since=since,
        step=step,
        totals=(await rows(TOTALS))[0],
        over_time=await rows(OVER_TIME, time_zone, step),
        by_key=await rows(BY_KEY),
        by_model=await rows(BY_MODEL),
        by_provider=await rows(BY_PROVIDER),
        by_error=await rows(BY_ERROR),
        routes=await rows(ROUTES),
    )
