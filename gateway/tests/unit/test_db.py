"""The database address, also in the form Neon shows it, and connections that break."""

import ssl
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from app.db import Database, DatabaseUnavailable, connect_options

NEON = "postgresql://me:p%40ss@ep-cool-name.ap-southeast-1.aws.neon.tech/neondb"


@pytest.mark.parametrize(
    "query",
    [
        "sslmode=require&channel_binding=require",  # what Neon shows
        "sslmode=require",
        "sslmode=verify-full&sslrootcert=system",
    ],
)
def test_an_encrypted_connection_checks_the_certificate(query):
    options = connect_options(f"{NEON}?{query}&application_name=gateway")
    assert options["dsn"] == f"{NEON}?application_name=gateway"
    assert options["ssl"].verify_mode is ssl.CERT_REQUIRED
    assert options["ssl"].check_hostname


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://switchboard:switchboard@postgres:5432/switchboard",
        f"{NEON}?sslmode=verify-full&sslrootcert=%2Fmy%2Froot.crt",  # their own authority
    ],
)
def test_other_addresses_stay_as_they_are(url):
    assert connect_options(url) == {"dsn": url}


async def test_a_connection_that_breaks_in_a_query_counts_as_an_outage():
    # So the request log tries again, instead of losing the row.
    pool = MagicMock()
    broken = asyncpg.InternalClientError("another operation is in progress")
    pool.acquire.return_value.__aexit__.side_effect = broken
    pool.acquire.return_value.__aenter__.return_value.execute = AsyncMock()
    with pytest.raises(DatabaseUnavailable):
        await Database(pool, connect_seconds=1).execute("INSERT")
