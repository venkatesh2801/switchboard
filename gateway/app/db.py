"""The Postgres connection pool, with a time limit on every wait."""

import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import asyncpg

QUERY_SECONDS = 5
IDLE_SECONDS = 120  # Neon drops connections when it falls asleep after 5 minutes

# OSError covers a refused connection, a failed DNS lookup and TimeoutError.
OUTAGES = (
    OSError,
    asyncpg.PostgresConnectionError,
    asyncpg.CannotConnectNowError,
    asyncpg.TooManyConnectionsError,
    asyncpg.AdminShutdownError,
    asyncpg.InternalClientError,  # the connection broke in the middle of a query
)


class DatabaseUnavailable(Exception):
    """Postgres can't be reached or didn't answer in time."""


def connect_options(url: str) -> dict[str, Any]:
    """Takes an address as Neon shows it, which asyncpg alone would refuse or trust too much.

    asyncpg doesn't know channel_binding. And with sslmode=require it encrypts, but doesn't
    check whose certificate it gets. So here every encrypted connection has its certificate
    checked against the authorities this computer trusts.
    """
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.pop("channel_binding", None)
    encrypted = query.get("sslmode") in ("require", "verify-ca", "verify-full")
    if not encrypted or query.get("sslrootcert", "system") != "system":
        return {"dsn": parts._replace(query=urlencode(query)).geturl()}
    del query["sslmode"]
    query.pop("sslrootcert", None)
    return {
        "dsn": parts._replace(query=urlencode(query)).geturl(),
        "ssl": ssl.create_default_context(),
    }


class Database:
    def __init__(self, pool: asyncpg.Pool, connect_seconds: float) -> None:
        self._pool = pool
        self._connect_seconds = connect_seconds

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=self._connect_seconds) as connection:
                yield connection
        except OUTAGES as exc:
            raise DatabaseUnavailable(str(exc) or type(exc).__name__) from exc

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        async with self._connection() as connection:
            return await connection.fetch(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        async with self._connection() as connection:
            return await connection.fetchrow(query, *args)

    async def execute(self, query: str, *args: Any) -> None:
        async with self._connection() as connection:
            await connection.execute(query, *args)


@asynccontextmanager
async def open_database(
    url: str, pool_size: int, connect_seconds: float = 2
) -> AsyncIterator[Database]:
    # Opening the pool connects once, so a wrong address stops startup.
    async with asyncpg.create_pool(
        **connect_options(url),
        min_size=1,
        max_size=pool_size,
        max_inactive_connection_lifetime=IDLE_SECONDS,
        timeout=10,
        command_timeout=QUERY_SECONDS,
    ) as pool:
        yield Database(pool, connect_seconds)
