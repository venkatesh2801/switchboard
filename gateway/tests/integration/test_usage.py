"""The dashboard's numbers, summed up by real Postgres."""

import itertools
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.errors import GatewayError
from app.keys import KeyStore
from app.routes.usage import UsageReport
from app.usage import Period, read_usage

pytestmark = pytest.mark.db
NOW = datetime.now(UTC)


async def log(db, attempts=(), created_at=NOW, **fields):
    """One request, plus (provider, error_code, latency_ms) for each call it took."""
    fields = {"status_code": 200, "latency_ms": 100, "provider": "groq", **fields}
    fields |= {"request_id": uuid.uuid4(), "created_at": created_at}
    fields.setdefault("cache_hit", False)
    places = ", ".join(f"${n}" for n in range(1, len(fields) + 1))
    await db.execute(
        f"INSERT INTO request_logs ({', '.join(fields)}) VALUES ({places})", *fields.values()
    )
    for number, (provider, error, latency) in enumerate(attempts, start=1):
        await db.execute(
            "INSERT INTO request_attempts VALUES ($1, $2, $3, $4, 'some-model', $5, $6)",
            fields["request_id"],
            number,
            created_at,
            provider,
            error,
            latency,
        )


async def report(db, period=Period.DAY, time_zone="UTC"):
    return UsageReport.model_validate(vars(await read_usage(db, period, time_zone)))


async def test_the_totals(db):
    cost = {"prompt_tokens": 10, "completion_tokens": 20, "cost_usd": Decimal("0.5")}
    for latency in range(1, 102):  # 1 to 101 ms, so the percentiles are round numbers
        await log(db, latency_ms=latency)
    await log(db, latency_ms=51, fell_back=True, **cost)
    await log(db, latency_ms=1, cache_hit=True, **(cost | {"cost_usd": Decimal(0)}))
    await log(db, latency_ms=9000, status_code=502, error_code="provider_error")
    await log(db, latency_ms=9000, error_code="client_disconnected")
    await log(db, created_at=NOW - timedelta(days=2), **cost)

    totals = (await report(db)).totals
    assert (totals.requests, totals.errors, totals.cache_hits, totals.rescued) == (105, 1, 1, 1)
    assert (totals.input_tokens, totals.output_tokens, totals.cost_usd) == (10, 20, Decimal("0.5"))
    assert totals.latency_ms.model_dump() == {"p50": 51, "p95": 96, "p99": 100}


async def test_usage_per_key_and_model(db):
    key_id = (await KeyStore(db).create("rag-app"))["id"]
    await log(db, api_key_id=key_id, requested_model="fast")
    await log(db, api_key_id=key_id, requested_model="slow", cost_usd=Decimal("0.1"))
    await log(db, api_key_id=key_id, requested_model="slow", cost_usd=Decimal("0.2"))
    await log(db, status_code=401, error_code="invalid_api_key", provider=None)

    usage = await report(db)
    assert [(row.key_id, row.name, row.requests, row.errors) for row in usage.by_key] == [
        (key_id, "rag-app", 3, 0),
        (None, None, 1, 1),
    ]
    assert [(row.model, row.requests, row.cost_usd) for row in usage.by_model] == [
        ("slow", 2, Decimal("0.3")),
        ("fast", 1, 0),
        (None, 1, 0),
    ]
    assert [(row.code, row.requests) for row in usage.by_error] == [("invalid_api_key", 1)]
    assert usage.by_key[1].latency_ms is None


async def test_a_failure_that_the_fallback_hid_still_counts_for_the_provider(db):
    await log(
        db,
        provider="openrouter",
        fell_back=True,
        cost_usd=Decimal("0.1"),
        attempts=[("groq", "provider_error", 5), ("groq", "timeout", 9), ("openrouter", None, 80)],
    )
    usage = await report(db)
    assert usage.totals.errors == 0
    groq, openrouter = usage.by_provider
    assert (groq.provider, groq.calls, groq.failed_calls, groq.latency_ms) == ("groq", 2, 2, None)
    assert (openrouter.calls, openrouter.failed_calls, openrouter.latency_ms.p50) == (1, 0, 80)
    assert (groq.cost_usd, openrouter.cost_usd) == (0, Decimal("0.1"))


async def test_routes_say_who_answered(db):
    key_id = (await KeyStore(db).create("rag-app"))["id"]
    for _ in range(3):
        await log(db, api_key_id=key_id)
    await log(db, api_key_id=key_id, error_code="client_disconnected")
    await log(db, api_key_id=key_id, cache_hit=True)
    await log(db, api_key_id=key_id, error_code="provider_error")

    routes = (await report(db)).routes
    assert {(row.provider, row.cache_hit, row.failed): row.requests for row in routes} == {
        ("groq", False, False): 4,
        (None, True, False): 1,
        (None, False, True): 1,
    }


@pytest.mark.parametrize(
    ("period", "steps", "length"),
    [
        (Period.DAY, 24, timedelta(hours=1)),
        (Period.WEEK, 7, timedelta(days=1)),
        (Period.MONTH, 30, timedelta(days=1)),
        (Period.QUARTER, 90, timedelta(days=1)),
    ],
)
async def test_quiet_steps_are_on_the_time_axis_too(db, period, steps, length):
    await log(db)
    over_time = (await report(db, period)).over_time
    assert len(over_time) == steps
    assert {b.start - a.start for a, b in itertools.pairwise(over_time)} == {length}
    assert [step.requests for step in over_time] == [0] * (steps - 1) + [1]


async def test_days_follow_the_viewers_time_zone(db):
    india = timedelta(hours=5, minutes=30)
    midnight = (NOW + india).replace(hour=0, minute=0, second=0, microsecond=0) - india
    await log(db, created_at=midnight)
    await log(db, created_at=midnight - timedelta(seconds=1))
    usage = await report(db, Period.WEEK, "Asia/Calcutta")
    assert [step.requests for step in usage.over_time][-2:] == [1, 1]
    assert usage.over_time[-1].start == (midnight + india).replace(tzinfo=None)
    assert usage.since == midnight - timedelta(days=6)


async def test_an_unknown_time_zone_is_the_callers_mistake(db):
    with pytest.raises(GatewayError) as caught:
        await read_usage(db, Period.DAY, "Mars/Base")
    assert caught.value.status == 400


async def test_an_empty_database(db):
    usage = await report(db)
    assert (usage.totals.requests, usage.totals.cost_usd, usage.totals.latency_ms) == (0, 0, None)
    assert usage.by_key == usage.by_provider == usage.routes == []
