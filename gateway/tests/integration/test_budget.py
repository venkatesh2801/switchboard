"""Monthly budgets against real Postgres: docker compose up, then pytest -m db."""

import asyncio
import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.budget import Budgets
from app.catalog import ModelAlias
from app.db import DatabaseUnavailable, open_database
from app.errors import GatewayError
from app.keys import KeyStore

pytestmark = pytest.mark.db

FAKE = ModelAlias(provider="fake", provider_model="fake-ok", max_output_tokens=10)
BODY = {"messages": [{"role": "user", "content": "hello"}]}


@pytest.fixture
def budgets(db):
    return Budgets(db)


@pytest.fixture
def new_key(db, budgets):
    async def create(budget):
        keys = KeyStore(db)
        created = await keys.create("test")
        await budgets.count_earlier_spending(created["id"])
        await keys.change(created["id"], {"budget_usd": Decimal(budget)})
        return await keys.verify(created["key"])

    return create


async def amounts(db, key):
    row = await KeyStore(db).get(key.id)
    return row["spent_usd"], row["held_usd"]


async def refused(call):
    with pytest.raises(GatewayError) as caught:
        await call
    return caught.value.body["code"]


async def test_a_hold_is_replaced_by_the_real_cost(db, budgets, new_key):
    key = await new_key("1")
    hold = await budgets.hold(key, FAKE, BODY)
    assert await amounts(db, key) == (0, hold.amount)
    await budgets.settle(hold, 1, 10)
    assert await amounts(db, key) == (Decimal("0.000021"), 0)
    assert hold.amount > Decimal("0.000021")


async def test_requests_at_the_same_moment_cannot_pass_the_budget(db, url, new_key):
    one = (await Budgets(db).hold(await new_key("1"), FAKE, BODY)).amount
    key = await new_key(one * 7 + one / 2)  # room for exactly seven
    # Two pools stand in for two gateways.
    async with open_database(url, pool_size=5) as other:
        stores = [Budgets(db), Budgets(other)]
        results = await asyncio.gather(
            *(stores[i % 2].hold(key, FAKE, BODY) for i in range(40)), return_exceptions=True
        )
    assert sum(not isinstance(result, Exception) for result in results) == 7
    codes = {result.body["code"] for result in results if isinstance(result, Exception)}
    assert codes == {"budget_exceeded"}
    assert await amounts(db, key) == (0, one * 7)


async def test_a_released_hold_makes_room_again(db, budgets, new_key):
    one = (await budgets.hold(await new_key("1"), FAKE, BODY)).amount
    key = await new_key(one)
    hold = await budgets.hold(key, FAKE, BODY)
    assert await refused(budgets.hold(key, FAKE, BODY)) == "budget_exceeded"
    await budgets.settle(hold, 0, 0)  # the provider refused it, so it cost nothing
    assert await amounts(db, key) == (0, 0)
    assert await budgets.hold(key, FAKE, BODY)


async def test_an_unknown_cost_spends_the_whole_hold(db, budgets, new_key):
    key = await new_key("1")
    hold = await budgets.hold(key, FAKE, BODY)
    await budgets.settle(hold, None, None)
    assert await amounts(db, key) == (hold.amount, 0)


async def test_after_a_crash_the_hold_still_counts(db, url, new_key):
    one = (await Budgets(db).hold(await new_key("1"), FAKE, BODY)).amount
    key = await new_key(one * Decimal("1.5"))
    async with open_database(url, pool_size=1) as crashed:
        await Budgets(crashed).hold(key, FAKE, BODY)  # and it never settles
    assert await refused(Budgets(db).hold(key, FAKE, BODY)) == "budget_exceeded"


async def test_a_new_month_starts_empty_and_old_replies_stay_in_the_old_one(
    db, budgets, new_key, monkeypatch
):
    one = (await budgets.hold(await new_key("1"), FAKE, BODY)).amount
    key = await new_key(one)
    monkeypatch.setattr("app.budget.this_month", lambda: date(2027, 1, 1))
    january = await budgets.hold(key, FAKE, BODY)
    monkeypatch.setattr("app.budget.this_month", lambda: date(2027, 2, 1))
    assert await budgets.hold(key, FAKE, BODY)
    await budgets.settle(january, 1, 10)
    rows = await db.fetch(
        "SELECT month, spent_usd, held_usd FROM budget_months "
        "WHERE api_key_id = $1 AND month >= '2027-01-01' ORDER BY month",
        key.id,
    )
    assert [tuple(row) for row in rows] == [
        (date(2027, 1, 1), Decimal("0.000021"), 0),
        (date(2027, 2, 1), 0, one),
    ]


async def test_a_zero_budget_allows_nothing_and_no_budget_allows_all(db, budgets, new_key):
    assert await refused(budgets.hold(await new_key("0"), FAKE, BODY)) == "budget_exceeded"
    free = await KeyStore(db).create("no budget")
    key = await KeyStore(db).verify(free["key"])
    assert await budgets.hold(key, FAKE, BODY) is None
    await budgets.settle(None, 1, 10)
    assert (free["budget_usd"], free["spent_usd"], free["held_usd"]) == (None, None, None)


async def test_a_model_without_a_price_is_refused(budgets, new_key):
    unpriced = ModelAlias(provider="fake", provider_model="new", max_output_tokens=10)
    code = await refused(budgets.hold(await new_key("1"), unpriced, BODY))
    assert code == "model_has_no_price"


async def test_a_first_budget_counts_what_was_spent_this_month(db, budgets):
    keys = KeyStore(db)
    key_id = (await keys.create("test"))["id"]
    for age, cost in [("0 days", "0.25"), ("40 days", "9")]:
        await db.execute(
            "INSERT INTO request_logs (request_id, api_key_id, status_code, latency_ms, "
            f"cost_usd, created_at) VALUES ($1, $2, 200, 1, $3, now() - interval '{age}')",
            str(uuid.uuid4()),
            key_id,
            Decimal(cost),
        )
    await budgets.count_earlier_spending(key_id)
    changed = await keys.change(key_id, {"budget_usd": Decimal(1)})
    assert changed["spent_usd"] == Decimal("0.25")

    # Changing it later must not count the same logs again.
    await budgets.count_earlier_spending(key_id)
    changed = await keys.change(key_id, {"budget_usd": Decimal(2)})
    assert changed["spent_usd"] == Decimal("0.25")


async def test_a_failed_settle_does_not_lose_the_reply(db, budgets, new_key, monkeypatch, caplog):
    hold = await budgets.hold(await new_key("1"), FAKE, BODY)

    async def down(*args):
        raise DatabaseUnavailable("refused")

    monkeypatch.setattr(db, "execute", down)
    await budgets.settle(hold, 1, 10)
    assert "Could not settle a hold" in caplog.text
