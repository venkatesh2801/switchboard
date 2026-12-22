"""The HTTP client for provider calls: httpx on the outside, aiohttp on the inside.

httpx has the nicer interface, but spends most of its time on managing connections. aiohttp
does the same work in about a quarter of the time.

There is a package for this combination, httpx-aiohttp. It doesn't fit here, because it reports
a dropped connection and a full pool as if the provider had never been reached or was too
slow. The budget and the circuit breaker depend on knowing the difference.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from typing import Self

import aiohttp
import httpx

KEEP_IDLE_SECONDS = 5


class AiohttpTransport(httpx.AsyncBaseTransport):
    def __init__(self, max_connections: int) -> None:
        # Not aiohttp's own limit, because it counts waiting for a free connection and opening
        # a new one as the same thing. Only the second says something about the provider.
        self._free = asyncio.Semaphore(max_connections)
        self._ssl = httpx.create_ssl_context()

    async def __aenter__(self) -> Self:
        self._session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=0, keepalive_timeout=KEEP_IDLE_SECONDS),
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False,  # httpx does it
        )
        return self

    async def aclose(self) -> None:
        await self._session.close()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        limits = request.extensions["timeout"]
        try:
            async with asyncio.timeout(limits["pool"]):
                await self._free.acquire()
        except TimeoutError as exc:
            raise httpx.PoolTimeout("No free connection") from exc

        try:
            with _errors_translated():
                response = await self._session.request(
                    request.method,
                    str(request.url),
                    headers=request.headers.multi_items(),
                    skip_auto_headers=("Accept", "Accept-Encoding", "User-Agent"),
                    data=await request.aread(),
                    allow_redirects=False,
                    ssl=self._ssl,
                    timeout=aiohttp.ClientTimeout(
                        connect=limits["connect"], sock_read=limits["read"]
                    ),
                )
        except BaseException:  # also when the caller gives up
            self._free.release()
            raise
        return httpx.Response(
            response.status,
            headers=response.raw_headers,
            stream=_Body(response, self._free.release),
        )


class _Body(httpx.AsyncByteStream):
    def __init__(self, response: aiohttp.ClientResponse, on_close: Callable[[], None]) -> None:
        self._response = response
        self._on_close = on_close
        self._closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with _errors_translated():
            async for part in self._response.content.iter_any():
                yield part

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        # After a whole reply, aiohttp has already kept the connection for the next request.
        # Before that, this closes it, so the provider can stop working on the reply.
        self._response.close()
        self._on_close()


@contextmanager
def _errors_translated() -> Iterator[None]:
    try:
        yield
    except aiohttp.ConnectionTimeoutError as exc:
        raise httpx.ConnectTimeout(str(exc)) from exc
    except aiohttp.ServerTimeoutError as exc:
        raise httpx.ReadTimeout(str(exc)) from exc
    except aiohttp.ClientConnectorError as exc:
        raise httpx.ConnectError(str(exc)) from exc
    except aiohttp.ClientError as exc:  # it was connected, then something broke
        raise httpx.ReadError(str(exc)) from exc
