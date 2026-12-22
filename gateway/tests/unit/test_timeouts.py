"""Each time limit against a real local server, because a mock can't be slow in the same way."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.breaker import Breaker
from app.catalog import ModelAlias
from app.main import build_client
from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from app.request_log import RequestRecord
from app.schemas import ChatCompletionRequest
from app.settings import Settings
from app.streaming import ChatStreamResponse, start_stream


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


async def test_a_client_that_leaves_frees_the_provider_connection():
    """Five clients leave in the middle of a reply, while the pool has room for one call."""
    closed = 0

    async def one_word_and_silence(reader, writer):
        nonlocal closed
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
        writer.write(b'data: {"choices": [{"delta": {"content": "hello"}}]}\n\n')
        while await reader.read(1000):
            pass
        closed += 1

    config = settings(max_provider_connections=1, pool_timeout_seconds=0.5)
    alias = ModelAlias(provider="p", provider_model="m", max_output_tokens=1)
    body = ChatCompletionRequest(model="m", messages=[{"role": "user", "content": "hi"}])
    async with server(one_word_and_silence) as url, build_client(config) as client:
        state = SimpleNamespace(
            adapters={"p": FakeAdapter(client, url, total_timeout=30)},
            budgets=AsyncMock(),
            breakers={"p": Breaker("p", 0, 30)},
            settings=config,
        )
        for _ in range(5):
            left = asyncio.Event()

            async def receive(left=left):
                await left.wait()
                return {"type": "http.disconnect"}

            async def send(message, left=left):
                if message.get("body"):
                    left.set()

            reply = await start_stream(state, None, alias, body, RequestRecord(request_id="r"))
            async with asyncio.timeout(1):
                await ChatStreamResponse(reply)({"type": "http"}, receive, send)
        await asyncio.sleep(0.05)
    assert closed == 5
