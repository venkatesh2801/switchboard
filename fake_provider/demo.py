"""Trigger every behaviour of a running fake provider and print what the client sees.

    uvicorn app.main:app --port 9000      (in one terminal)
    python demo.py                   (in another)
"""

import asyncio
import os
import time

import httpx

BASE_URL = os.getenv("FAKE_URL", "http://127.0.0.1:9000")
DEAD_URL = "http://127.0.0.1:9999"  # nothing should be listening here
CLIENT_TIMEOUT = httpx.Timeout(connect=2, read=8, write=2, pool=2)


def body(model: str, stream: bool = False) -> dict:
    return {"model": model, "stream": stream, "messages": [{"role": "user", "content": "hi"}]}


async def plain(client: httpx.AsyncClient, label: str, url: str, model: str) -> None:
    start = time.perf_counter()
    try:
        r = await client.post(f"{url}/v1/chat/completions", json=body(model))
        seen = f"HTTP {r.status_code}  retry-after={r.headers.get('retry-after')}  {r.text[:90]}"
    except httpx.HTTPError as exc:
        seen = f"{type(exc).__name__} (no HTTP response at all)"
    print(f"{label:<20}{time.perf_counter() - start:6.2f}s  {seen}")


async def streamed(client: httpx.AsyncClient, model: str) -> None:
    start = time.perf_counter()
    async with client.stream("POST", f"{BASE_URL}/v1/chat/completions", json=body(model, True)) as r:
        headers_at = time.perf_counter() - start
        first_at = None
        async for line in r.aiter_lines():
            if first_at is None and line:
                first_at = time.perf_counter() - start
    print(f"{model + ' stream':<30}headers {headers_at:.2f}s, first event {first_at:.2f}s, "
          f"end {time.perf_counter() - start:.2f}s")


async def main() -> None:
    async with httpx.AsyncClient(timeout=CLIENT_TIMEOUT) as client:
        await plain(client, "ok", BASE_URL, "fake-ok")
        await plain(client, "rate limit", BASE_URL, "fake-429")
        await plain(client, "server error", BASE_URL, "fake-500")
        await plain(client, "not JSON", BASE_URL, "fake-not-json")
        await plain(client, "timeout", BASE_URL, "fake-timeout")
        await plain(client, "connection refused", DEAD_URL, "fake-ok")
        await streamed(client, "fake-ok")
        await streamed(client, "fake-slow-first-token")


asyncio.run(main())
