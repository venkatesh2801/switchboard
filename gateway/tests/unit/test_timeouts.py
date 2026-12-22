"""Each time limit against a real local server, because a mock can't be slow in the same way."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.main import build_client
from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from app.settings import Settings


def settings(**overrides):
    return Settings(
        database_url="unused",
        redis_url="unused",
        admin_token="an-admin-token-for-tests",
        **overrides,
    )


@asynccontextmanager
async def server(handle):
    async def handle_and_close(reader, writer):
        try:
            await handle(reader, writer)
        except ConnectionError:
            pass
        finally:
            writer.close()

    running = await asyncio.start_server(handle_and_close, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{running.sockets[0].getsockname()[1]}/v1"
    finally:
        running.close()


async def silent(reader, writer):
    await asyncio.sleep(1)


async def dripping(reader, writer):
    """Never silent for long, and never finished."""
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
    for _ in range(40):
        writer.write(b" ")
        await writer.drain()
        await asyncio.sleep(0.05)


async def failure_of(call):
    with pytest.raises(ProviderError) as caught:
        await call
    return caught.value.kind


async def test_a_silent_provider_hits_the_read_limit():
    config = settings(read_timeout_seconds=0.1)
    async with server(silent) as url, build_client(config) as client:
        call = FakeAdapter(client, url, total_timeout=30).chat_completion({})
        assert await failure_of(call) is ErrorKind.TIMEOUT


async def test_a_dripping_provider_hits_the_total_limit():
    config = settings(read_timeout_seconds=30)
    async with server(dripping) as url, build_client(config) as client:
        call = FakeAdapter(client, url, total_timeout=0.3).chat_completion({})
        async with asyncio.timeout(1.5):
            assert await failure_of(call) is ErrorKind.TIMEOUT


async def test_a_full_connection_pool_is_not_blamed_on_the_provider():
    config = settings(
        max_provider_connections=1, pool_timeout_seconds=0.1, read_timeout_seconds=0.6
    )
    async with server(silent) as url, build_client(config) as client:
        adapter = FakeAdapter(client, url, total_timeout=30)
        kinds = await asyncio.gather(
            failure_of(adapter.chat_completion({})), failure_of(adapter.chat_completion({}))
        )
    assert sorted(kinds) == [ErrorKind.OVERLOADED, ErrorKind.TIMEOUT]
