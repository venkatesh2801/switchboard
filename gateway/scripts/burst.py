"""Send many requests to the local gateway at once, and time /health meanwhile.

    uv run python scripts/burst.py fake-ok 10

Set SWITCHBOARD_KEY to an issued key first. Runs only while the gateway is in fake mode.
"""

import asyncio
import os
import sys
import time
from collections import Counter

import httpx

GATEWAY = "http://localhost:8000"


async def send(client: httpx.AsyncClient, model: str) -> str:
    body = {"model": model, "messages": [{"role": "user", "content": "hi"}]}
    response = await client.post("/v1/chat/completions", json=body)
    error = response.json().get("error")
    return f"{response.status_code} {error['code'] if error else 'ok'}"


async def time_health(client: httpx.AsyncClient) -> float:
    await asyncio.sleep(0.3)  # let the burst arrive first
    started = time.perf_counter()
    await client.get("/health")
    return time.perf_counter() - started


async def main(model: str, count: int) -> None:
    limits = httpx.Limits(max_connections=None)
    headers = {
        "Authorization": f"Bearer {os.environ['SWITCHBOARD_KEY']}",
        "Cache-Control": "no-cache",
    }
    async with httpx.AsyncClient(
        base_url=GATEWAY, headers=headers, timeout=60, limits=limits
    ) as client:
        if (await client.get("/health")).json().get("provider_mode") != "fake":
            sys.exit("Refusing to run: the gateway can reach real providers.")
        started = time.perf_counter()
        health = asyncio.create_task(time_health(client))
        results = await asyncio.gather(*(send(client, model) for _ in range(count)))
        print(f"{count} x {model} took {time.perf_counter() - started:.1f}s")
        for result, times in Counter(results).items():
            print(f"  {times} x {result}")
        print(f"  /health took {await health:.2f}s")


asyncio.run(main(sys.argv[1], int(sys.argv[2])))
