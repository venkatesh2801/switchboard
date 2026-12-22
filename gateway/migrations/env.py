"""Runs the migrations. Alembic loads this file; DATABASE_URL says which database."""

import asyncio
import os

import asyncpg
from alembic import context
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db import connect_options

LOCK = 6_318_745_201  # any number that nothing else in this database uses


async def connect() -> asyncpg.Connection:
    return await asyncpg.connect(**connect_options(os.environ["DATABASE_URL"]), timeout=30)


def run(connection) -> None:
    context.configure(connection=connection)
    with context.begin_transaction():
        # Gateways that start together take turns. The first one does the work.
        connection.execute(text(f"SELECT pg_advisory_xact_lock({LOCK})"))
        context.run_migrations()


async def main() -> None:
    engine = create_async_engine("postgresql+asyncpg://", async_creator=connect, poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run)
        await connection.commit()
    await engine.dispose()


asyncio.run(main())
