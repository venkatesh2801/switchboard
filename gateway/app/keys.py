"""The API keys Switchboard issues. Only a hash is stored, so a lost key can't be recovered.

A key looks like sb_<prefix>_<secret>. The prefix finds the row; the hash proves the key.
SHA-256 is enough because the secret is 32 random bytes. A slow password hash would only
add work to every request.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Any

from app.db import Database

COLUMNS = "id, name, key_prefix, requests_per_minute, created_at, revoked_at"


@dataclass
class ApiKey:
    """What a request needs to know about the key that sent it."""

    id: int
    requests_per_minute: int | None  # None means no limit


def new_key() -> tuple[str, str]:
    """Return a prefix and the full key."""
    prefix = secrets.token_hex(4)
    return prefix, f"sb_{prefix}_{secrets.token_urlsafe(32)}"


def hash_key(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


def prefix_of(key: str) -> str | None:
    parts = key.split("_", 2)  # the secret may contain underscores too
    if len(parts) != 3 or parts[0] != "sb" or len(parts[1]) != 8 or not key.isascii():
        return None
    return parts[1]


class KeyStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def verify(self, key: str) -> ApiKey | None:
        """Return the key, or None if it is unknown, wrong or revoked."""
        prefix = prefix_of(key)
        if prefix is None:
            return None
        row = await self._db.fetchrow(
            "SELECT id, key_hash, requests_per_minute FROM api_keys "
            "WHERE key_prefix = $1 AND revoked_at IS NULL",
            prefix,
        )
        if row is None or not hmac.compare_digest(row["key_hash"], hash_key(key)):
            return None
        return ApiKey(row["id"], row["requests_per_minute"])

    async def create(self, name: str) -> dict[str, Any]:
        """Return the new row plus the full key, which can't be read again later."""
        prefix, key = new_key()
        row = await self._db.fetchrow(
            "INSERT INTO api_keys (name, key_prefix, key_hash) VALUES ($1, $2, $3) "
            f"RETURNING {COLUMNS}",
            name,
            prefix,
            hash_key(key),
        )
        return dict(row) | {"key": key}

    async def list_all(self) -> list[dict[str, Any]]:
        return [
            dict(row) for row in await self._db.fetch(f"SELECT {COLUMNS} FROM api_keys ORDER BY id")
        ]

    async def set_rate_limit(
        self, key_id: int, requests_per_minute: int | None
    ) -> dict[str, Any] | None:
        """Return the changed row, or None if there is no such key."""
        row = await self._db.fetchrow(
            f"UPDATE api_keys SET requests_per_minute = $2 WHERE id = $1 RETURNING {COLUMNS}",
            key_id,
            requests_per_minute,
        )
        return dict(row) if row else None

    async def revoke(self, key_id: int) -> bool:
        """Return False if there is no such key. Revoking twice keeps the first date."""
        row = await self._db.fetchrow(
            "UPDATE api_keys SET revoked_at = coalesce(revoked_at, now()) "
            "WHERE id = $1 RETURNING id",
            key_id,
        )
        return row is not None
