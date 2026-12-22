"""Each test that uses the database gets its own, which is dropped afterwards."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest

from app.db import open_database

SERVER = os.environ.get("TEST_POSTGRES_URL", "postgresql://switchboard:switchboard@localhost:5433")


def run_alembic(url, *args):
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=Path(__file__).parents[2],
        env=os.environ | {"DATABASE_URL": url},
        check=True,
    )


@pytest.fixture
def alembic():
    return run_alembic


@pytest.fixture
async def url():
    name = f"switchboard_test_{uuid.uuid4().hex[:12]}"
    admin = await asyncpg.connect(f"{SERVER}/postgres")
    await admin.execute(f"CREATE DATABASE {name}")
    try:
        run_alembic(f"{SERVER}/{name}", "upgrade", "head")
        yield f"{SERVER}/{name}"
    finally:
        await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        await admin.close()


@pytest.fixture
async def db(url):
    async with open_database(url, pool_size=2) as db:
        yield db
