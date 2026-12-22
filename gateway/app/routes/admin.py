"""Create, list and revoke API keys. Every route needs ADMIN_TOKEN."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field

from app.auth import require_admin
from app.errors import INVALID, GatewayError

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


class NewKey(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")


class Key(BaseModel):
    id: int
    name: str
    key_prefix: str
    created_at: datetime
    revoked_at: datetime | None


class CreatedKey(Key):
    key: str  # shown only this once


@router.post("/keys", status_code=201)
async def create_key(body: NewKey, request: Request) -> CreatedKey:
    return CreatedKey(**await request.app.state.keys.create(body.name))


@router.get("/keys")
async def list_keys(request: Request) -> list[Key]:
    return [Key(**row) for row in await request.app.state.keys.list_all()]


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: Annotated[int, Path(ge=1, lt=2**63)], request: Request) -> None:
    if not await request.app.state.keys.revoke(key_id):
        raise GatewayError(404, f"No key with id {key_id}", INVALID, "key_not_found", "key_id")
