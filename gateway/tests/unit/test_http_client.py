"""Real connections to a small server that misbehaves on purpose."""

from contextlib import asynccontextmanager

import pytest

from app.main import build_client
from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from tests.unit.test_timeouts import server, settings

REPLY = b'HTTP/1.1 200 OK\r\nContent-Length: 15\r\n\r\n{"choices": []}'


@asynccontextmanager
async def adapter_for(handler):
    async with server(handler) as url, build_client(settings()) as client:
        yield FakeAdapter(client, url, total_timeout=5)


async def read_request(reader):
    head = await reader.readuntil(b"\r\n\r\n")
    length = int(head.lower().split(b"content-length: ")[1].split(b"\r\n")[0])
    return await reader.readexactly(length)


async def error_of(adapter):
    with pytest.raises(ProviderError) as caught:
        await adapter.chat_completion({})
    return caught.value.kind, caught.value.may_have_cost


async def test_a_connection_is_used_again_after_a_whole_reply():
    connections = 0

    async def polite(reader, writer):
        nonlocal connections
        connections += 1
        while True:
            await read_request(reader)
            writer.write(REPLY)

    async with adapter_for(polite) as adapter:
        for _ in range(5):
            await adapter.chat_completion({})
    assert connections == 1


@pytest.mark.parametrize("sent", [b"", b"HTTP/1.1 200 OK\r\n", REPLY[:-5], b"what?\r\n\r\n"])
async def test_a_connection_that_breaks_after_the_question_may_have_cost(sent):
    async def breaks(reader, writer):
        await read_request(reader)
        writer.write(sent)
        writer.close()

    async with adapter_for(breaks) as adapter:
        assert await error_of(adapter) == (ErrorKind.FAILED, True)


async def test_a_refused_connection_cost_nothing():
    async with adapter_for(None) as adapter:
        adapter._url = "http://127.0.0.1:1/chat/completions"
        assert await error_of(adapter) == (ErrorKind.UNREACHABLE, False)


async def test_a_caller_that_gives_up_frees_its_place():
    async def silent(reader, writer):
        await reader.read()

    config = settings(max_provider_connections=1, pool_timeout_seconds=0.2)
    async with server(silent) as url, build_client(config) as client:
        adapter = FakeAdapter(client, url, total_timeout=0.05)
        for _ in range(3):
            assert await error_of(adapter) == (ErrorKind.TIMEOUT, True)
