"""Send many requests to the local gateway at once, and time /health meanwhile.

    uv run python scripts/burst.py fake-ok 10
"""

import asyncio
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
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=60, limits=limits) as client:
        started = time.perf_counter()
        health = asyncio.create_task(time_health(client))
        results = await asyncio.gather(*(send(client, model) for _ in range(count)))
        print(f"{count} x {model} took {time.perf_counter() - started:.1f}s")
        for result, times in Counter(results).items():
            print(f"  {times} x {result}")
        print(f"  /health took {await health:.2f}s")


asyncio.run(main(sys.argv[1], int(sys.argv[2])))
