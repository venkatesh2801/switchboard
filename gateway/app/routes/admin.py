"""API keys and the state of the providers. Every route needs ADMIN_TOKEN."""

import asyncio
import math
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator

from app.auth import require_admin
from app.body import JsonBody
from app.errors import INVALID, GatewayError

# Written in full, because Decimal turns a small zero into "0E-8".
Usd = Annotated[Decimal, PlainSerializer(lambda amount: f"{amount:f}", return_type=str)]
KeyId = Annotated[int, Path(ge=1, lt=2**63)]
SMALL = 10_000  # bytes of a request body

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


class NewKey(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")


class KeyChange(BaseModel):
    """Only the fields that are sent change. Null removes a limit."""

    model_config = ConfigDict(extra="forbid")  # a typo must not look like success

    requests_per_minute: Annotated[int, Field(ge=1, le=100_000)] | None = None
    budget_usd: Annotated[Decimal, Field(ge=0, le=100_000, decimal_places=6)] | None = None

    @model_validator(mode="after")
    def something_is_sent(self) -> "KeyChange":
        if not self.model_fields_set:
            raise ValueError("send requests_per_minute or budget_usd")
        return self


class Key(BaseModel):
    id: int
    name: str
    key_prefix: str
    requests_per_minute: int | None
    budget_usd: Usd | None
    spent_usd: Usd | None  # this month
    held_usd: Usd | None  # for requests still waiting for their reply
    created_at: datetime
    revoked_at: datetime | None


class CreatedKey(Key):
    key: str  # shown only this once


@router.post("/keys", status_code=201)
async def create_key(
    body: Annotated[NewKey, Depends(JsonBody(NewKey, SMALL))], request: Request
) -> CreatedKey:
    return CreatedKey(**await request.app.state.keys.create(body.name))


@router.get("/keys")
async def list_keys(request: Request) -> list[Key]:
    return [Key(**row) for row in await request.app.state.keys.list_all()]


@router.patch("/keys/{key_id}")
async def change_key(
    key_id: KeyId, body: Annotated[KeyChange, Depends(JsonBody(KeyChange, SMALL))], request: Request
) -> Key:
    changes = body.model_dump(exclude_unset=True)
    if changes.get("budget_usd") is not None:
        await request.app.state.budgets.count_earlier_spending(key_id)
    row = await request.app.state.keys.change(key_id, changes)
    if row is None:
        raise no_such_key(key_id)
    return Key(**row)


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: KeyId, request: Request) -> None:
    if not await request.app.state.keys.revoke(key_id):
        raise no_such_key(key_id)


class Provider(BaseModel):
    name: str
    status: Literal["ok", "paused", "testing"]  # testing: the next request decides
    failures_in_a_row: int
    paused_for_seconds: int


@router.get("/providers")
async def list_providers(request: Request) -> list[Provider]:
    breakers = request.app.state.breakers
    await asyncio.gather(*(breaker.renew() for breaker in breakers.values()))
    return [
        Provider(
            name=name,
            status=breaker.status,
            failures_in_a_row=breaker.failures,
            paused_for_seconds=math.ceil(breaker.seconds_left),
        )
        for name, breaker in breakers.items()
    ]


def no_such_key(key_id: int) -> GatewayError:
    return GatewayError(404, f"No key with id {key_id}", INVALID, "key_not_found", "key_id")
