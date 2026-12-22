"""The Postgres connection pool, with a time limit on every wait."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg

ACQUIRE_SECONDS = 2
QUERY_SECONDS = 5

# OSError covers a refused connection, a failed DNS lookup and TimeoutError.
OUTAGES = (
    OSError,
    asyncpg.PostgresConnectionError,
    asyncpg.CannotConnectNowError,
    asyncpg.TooManyConnectionsError,
    asyncpg.AdminShutdownError,
)


class DatabaseUnavailable(Exception):
    """Postgres can't be reached or didn't answer in time."""


class Database:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=ACQUIRE_SECONDS) as connection:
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
async def open_database(url: str, pool_size: int) -> AsyncIterator[Database]:
    # Opening the pool connects once, so a wrong address stops startup.
    async with asyncpg.create_pool(
        url, min_size=1, max_size=pool_size, timeout=10, command_timeout=QUERY_SECONDS
    ) as pool:
        yield Database(pool)
