"""Keys, logs and migrations against real Postgres: docker compose up, then pytest -m db.

Each run makes its own database and drops it, so your own data is never touched.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app import request_log
from app.db import DatabaseUnavailable, open_database
from app.keys import KeyStore, hash_key
from app.request_log import Attempt, RequestLogWriter, RequestRecord

pytestmark = pytest.mark.db


async def write(db, **fields):
    record = RequestRecord(request_id=str(uuid.uuid4()), **fields)
    log = RequestLogWriter(db)
    log.write_soon(record)
    await log.drain()
    return await db.fetchrow("SELECT * FROM request_logs WHERE request_id = $1", record.request_id)


async def test_a_key_works_until_it_is_revoked(db):
    keys = KeyStore(db)
    created = await keys.create("rag-app")
    key = created["key"]
    assert (await keys.verify(key)).id == created["id"]
    assert await keys.verify(key + "x") is None
    assert await keys.verify("sb_00000000_unknown") is None

    assert await keys.revoke(created["id"])
    assert await keys.verify(key) is None
    first = (await keys.list_all())[0]["revoked_at"]
    assert await keys.revoke(created["id"])  # again: still true, same date
    assert (await keys.list_all())[0]["revoked_at"] == first
    assert not await keys.revoke(999)


async def test_a_rate_limit_can_be_set_and_removed(db):
    keys = KeyStore(db)
    created = await keys.create("rag-app")
    assert created["requests_per_minute"] is None
    assert (await keys.change(created["id"], {"requests_per_minute": 20}))[
        "requests_per_minute"
    ] == 20
    assert (await keys.verify(created["key"])).requests_per_minute == 20
    await keys.change(created["id"], {"requests_per_minute": None})
    assert (await keys.verify(created["key"])).requests_per_minute is None
    assert await keys.change(999, {"requests_per_minute": 20}) is None


async def test_the_key_itself_is_not_stored(db):
    key = (await KeyStore(db).create("rag-app"))["key"]
    row = await db.fetchrow("SELECT * FROM api_keys")
    assert row["key_hash"] == hash_key(key)
    assert key not in str(dict(row))
    assert "key_hash" not in (await KeyStore(db).list_all())[0]


async def test_a_logged_request_has_its_exact_cost(db):
    key_id = (await KeyStore(db).create("rag-app"))["id"]
    row = await write(
        db,
        api_key_id=key_id,
        requested_model="fake-ok",
        provider="fake",
        provider_model="fake-ok",
        prompt_tokens=5,
        completion_tokens=10,
        status_code=200,
        latency_ms=12,
    )
    assert row["cost_usd"] == Decimal("0.000025")  # 5 x $1 + 10 x $2, per million
    assert (row["api_key_id"], row["status_code"], row["latency_ms"]) == (key_id, 200, 12)
    assert (row["cache_hit"], row["retry_count"], row["fell_back"]) == (False, 0, False)


async def test_a_cache_hit_costs_nothing(db):
    row = await write(
        db,
        provider="fake",
        provider_model="fake-ok",
        prompt_tokens=5,
        completion_tokens=10,
        cache_hit=True,
    )
    assert (row["cache_hit"], row["cost_usd"], row["completion_tokens"]) == (True, 0, 10)


async def test_an_unknown_cost_is_null_not_zero(db):
    tokens = {"prompt_tokens": 5, "completion_tokens": 10}
    no_price = await write(db, provider="fake", provider_model="unpriced", **tokens)
    no_tokens = await write(db, provider="fake", provider_model="fake-ok")
    rejected = await write(db, status_code=401, error_code="invalid_api_key")
    assert [row["cost_usd"] for row in (no_price, no_tokens, rejected)] == [None, None, None]


async def test_a_new_price_applies_only_once_it_has_started(db):
    now = datetime.now(UTC)
    for start, price in [(now - timedelta(minutes=1), 3), (now + timedelta(days=1), 100)]:
        await db.execute(
            "INSERT INTO model_prices VALUES ('fake', 'fake-ok', $1, $2, $2)", start, Decimal(price)
        )
    row = await write(
        db, provider="fake", provider_model="fake-ok", prompt_tokens=1, completion_tokens=1
    )
    assert row["cost_usd"] == Decimal("0.000006")


async def test_every_attempt_is_logged_in_order(db):
    attempts = [
        Attempt("fake_down", "fake-ok", "provider_unreachable", 3),
        Attempt("fake", "fake-ok", None, 40),
    ]
    row = await write(db, provider="fake", retry_count=0, fell_back=True, attempts=attempts)
    assert (row["fell_back"], row["retry_count"]) == (True, 0)
    rows = await db.fetch(
        "SELECT attempt, provider, provider_model, error_code, latency_ms FROM request_attempts "
        "WHERE request_id = $1 ORDER BY attempt",
        row["request_id"],
    )
    assert [tuple(r) for r in rows] == [
        (1, "fake_down", "fake-ok", "provider_unreachable", 3),
        (2, "fake", "fake-ok", None, 40),
    ]


async def test_a_failed_write_does_not_raise(db, caplog):
    assert await write(db, api_key_id=999) is None  # no such key
    assert "Lost the log of request" in caplog.text


async def test_a_busy_pool_gives_up_instead_of_hanging(url, monkeypatch):
    monkeypatch.setattr("app.db.ACQUIRE_SECONDS", 0.2)
    async with open_database(url, pool_size=1) as db:
        slow = asyncio.create_task(db.execute("SELECT pg_sleep(1)"))
        await asyncio.sleep(0.1)
        with pytest.raises(DatabaseUnavailable):
            await db.fetchrow("SELECT 1")
        await slow


async def test_migrations_can_be_undone(url, alembic):
    alembic(url, "downgrade", "base")
    alembic(url, "upgrade", "head")


async def test_gateways_that_start_together_take_turns_with_the_migrations(url, alembic):
    alembic(url, "downgrade", "base")
    async with asyncio.TaskGroup() as gateways:
        for _ in range(4):
            gateways.create_task(asyncio.to_thread(alembic, url, "upgrade", "head"))


class UnsteadyDatabase:
    """Real Postgres, but the first writes fail."""

    def __init__(self, db, failures):
        self.db = db
        self.failures = failures
        self.writes = 0

    async def execute(self, *args):
        self.writes += 1
        if self.failures:
            raise self.failures.pop(0)
        await self.db.execute(*args)


def write_many(db, count):
    log = RequestLogWriter(db)
    for _ in range(count):
        attempts = [Attempt("groq", "m", "provider_error", 5), Attempt("fake", "fake-ok", None, 7)]
        record = RequestRecord(request_id=str(uuid.uuid4()), attempts=attempts)
        log.write_soon(record)
    return log


async def count_rows(db):
    return [
        (await db.fetchrow(f"SELECT count(*) FROM {table}"))["count"]
        for table in ("request_logs", "request_attempts")
    ]


async def test_a_busy_gateway_writes_many_rows_at_once(db, monkeypatch):
    monkeypatch.setattr(request_log, "MOST_ROWS", 40)
    counting = UnsteadyDatabase(db, [])
    await write_many(counting, 100).drain()
    assert await count_rows(db) == [100, 200]
    assert counting.writes == 6  # 40, 40 and 20 rows, each into two tables


async def test_a_short_outage_loses_and_doubles_nothing(db, monkeypatch):
    monkeypatch.setattr(request_log, "RETRY_SECONDS", 0)
    outage = DatabaseUnavailable("gone")
    await write_many(UnsteadyDatabase(db, [outage, outage]), 3).drain()
    assert await count_rows(db) == [3, 6]

    # Now the first table works and the second fails, so the rows are sent again.
    class FailsOnce(UnsteadyDatabase):
        async def execute(self, *args):
            if self.writes == 1:
                self.failures = [outage]
            await super().execute(*args)

    await write_many(FailsOnce(db, []), 3).drain()
    assert await count_rows(db) == [6, 12]


async def test_a_row_that_postgres_refuses_does_not_take_the_others_with_it(db):
    log = write_many(db, 2)
    log.write_soon(RequestRecord(request_id=str(uuid.uuid4()), error_code="from \x00 outside"))
    log.write_soon(RequestRecord(request_id=str(uuid.uuid4())))
    await log.drain()
    assert await count_rows(db) == [3, 4]
