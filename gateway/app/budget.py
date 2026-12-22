"""Keeps each API key inside its monthly budget.

The real cost is known only after the reply, but the budget must be checked before the
call. So each request first holds the most it could cost, and the hold is replaced by the
real cost afterwards. Spent plus held can never pass the budget, however many requests
arrive together.

If the gateway dies in between, the hold stays and counts against that month. The provider
may have charged for the call, so forgetting it could break the cap.

This lives in Postgres, not Redis, because it must survive a restart.
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.catalog import ModelAlias
from app.db import Database, DatabaseUnavailable
from app.errors import INVALID, GatewayError
from app.keys import ApiKey

logger = logging.getLogger("switchboard")

MILLION = 1_000_000
# Providers wrap messages in a template that also counts as input.
TEMPLATE_TOKENS = 200

PRICE = """
    SELECT input_usd_per_mtok, output_usd_per_mtok FROM model_prices
    WHERE provider = $1 AND provider_model = $2 AND effective_from <= now()
    ORDER BY effective_from DESC
    LIMIT 1
"""

# One statement, so the check and the hold can't be separated. When two requests arrive
# together, the second waits for the row and then checks against the first one's result.
HOLD = """
    INSERT INTO budget_months AS m (api_key_id, month, held_usd)
    SELECT $1::bigint, $2::date, $3::numeric WHERE $3::numeric <= $4::numeric
    ON CONFLICT (api_key_id, month) DO UPDATE SET held_usd = m.held_usd + $3::numeric
        WHERE m.spent_usd + m.held_usd + $3::numeric <= $4::numeric
    RETURNING 1
"""

SETTLE = """
    UPDATE budget_months SET held_usd = held_usd - $3::numeric, spent_usd = spent_usd + $4::numeric
    WHERE api_key_id = $1 AND month = $2
"""

# A key that had no budget until now may have spent something this month already.
COUNT_EARLIER_SPENDING = """
    INSERT INTO budget_months AS m (api_key_id, month, spent_usd)
    SELECT id, $2::date, (
        SELECT coalesce(sum(cost_usd), 0) FROM request_logs
        WHERE api_key_id = $1 AND created_at >= $2::date::timestamp AT TIME ZONE 'UTC'
    )
    FROM api_keys WHERE id = $1 AND budget_usd IS NULL
    ON CONFLICT (api_key_id, month) DO UPDATE
        SET spent_usd = greatest(m.spent_usd, excluded.spent_usd)
"""


@dataclass
class Price:
    input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        total = input_tokens * self.input_usd_per_mtok + output_tokens * self.output_usd_per_mtok
        return round(total / MILLION, 8)  # the same precision as the database


@dataclass
class Hold:
    key_id: int
    month: date  # a reply after midnight still belongs to the month it was asked in
    amount: Decimal
    price: Price


def this_month() -> date:
    return datetime.now(UTC).date().replace(day=1)


def most_input_tokens(body: dict[str, Any]) -> int:
    """A token is at least one byte of text, so this is high, but never too low.

    It does not hold for images, which are sent as a short link. No model here takes them.
    """
    return len(json.dumps(body, ensure_ascii=False).encode(errors="replace")) + TEMPLATE_TOKENS


def most_output_tokens(body: dict[str, Any], model_maximum: int) -> int:
    limits = [body.get("max_completion_tokens"), body.get("max_tokens")]
    limits = [limit for limit in limits if type(limit) is int and limit > 0]
    replies = body.get("n")
    replies = min(max(replies, 1), 1000) if type(replies) is int else 1
    return min(max(limits, default=model_maximum), model_maximum) * replies


class Budgets:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def hold(self, key: ApiKey, alias: ModelAlias, body: dict[str, Any]) -> Hold | None:
        """Hold the most this request could cost, or refuse it. None if the key has no budget."""
        if key.budget_usd is None:
            return None

        row = await self._db.fetchrow(PRICE, alias.provider, alias.provider_model)
        if row is None:
            raise GatewayError(
                400,
                "This key has a budget, but the model has no price to check it against",
                INVALID,
                "model_has_no_price",
                "model",
            )
        price = Price(**row)
        amount = price.cost(
            most_input_tokens(body), most_output_tokens(body, alias.max_output_tokens)
        )
        hold = Hold(key.id, this_month(), amount, price)
        if not await self._db.fetchrow(HOLD, hold.key_id, hold.month, amount, key.budget_usd):
            raise await self._refusal(hold, key.budget_usd)
        return hold

    async def _refusal(self, hold: Hold, budget: Decimal) -> GatewayError:
        row = await self._db.fetchrow(
            "SELECT spent_usd + held_usd AS used FROM budget_months "
            "WHERE api_key_id = $1 AND month = $2",
            hold.key_id,
            hold.month,
        )
        left = max(budget - (row["used"] if row else 0), Decimal(0))
        return GatewayError(
            429,
            f"This request could cost up to ${hold.amount:.6f}, but only ${left:.6f} is left of "
            f"this key's ${budget:.6f} budget for the month. "
            "A lower max_completion_tokens may make it fit.",
            "insufficient_quota",
            "budget_exceeded",
        )

    async def settle(
        self, hold: Hold | None, input_tokens: int | None, output_tokens: int | None
    ) -> None:
        """Replace the hold with the real cost. If the tokens are unknown, spend all of it."""
        if hold is None:
            return
        if input_tokens is None or output_tokens is None:
            cost = hold.amount
        else:
            cost = hold.price.cost(input_tokens, output_tokens)
        try:
            await self._db.execute(SETTLE, hold.key_id, hold.month, hold.amount, cost)
        except DatabaseUnavailable as exc:
            # The client should still get its reply. The hold stays, so the cap is safe.
            logger.error("Could not settle a hold of $%s: %s", hold.amount, exc)

    async def count_earlier_spending(self, key_id: int) -> None:
        """Call before giving a key its first budget."""
        await self._db.execute(COUNT_EARLIER_SPENDING, key_id, this_month())
