"""What each fake model does. To add a failure, write a function and list it below.

"Connection refused" is not here on purpose: once this code is running, the
connection has already been accepted. To see it, call a port nobody listens on.
"""

import asyncio
import os

from fastapi.responses import HTMLResponse

from app.replies import ChatRequest, error, reply

HANG_SECONDS = float(os.getenv("FAKE_HANG_SECONDS", "60"))
SLOW_SECONDS = float(os.getenv("FAKE_SLOW_SECONDS", "3"))


async def ok(req: ChatRequest):
    return await reply(req)


async def rate_limited(req: ChatRequest):
    return error(429, "Rate limit reached (fake).", "requests", "rate_limit_exceeded",
                 headers={"Retry-After": "1"})


async def server_error(req: ChatRequest):
    return error(500, "The server had an error (fake).", "server_error", "server_error")


async def not_json(req: ChatRequest):
    # A 200 that is not a success: what a broken proxy in the middle can send.
    return HTMLResponse("<html><body>Something went wrong</body></html>")


async def timeout(req: ChatRequest):
    # Nothing has been sent yet, not even the status line.
    await asyncio.sleep(HANG_SECONDS)
    return await reply(req)


async def slow_first_token(req: ChatRequest):
    return await reply(req, first_token_delay=SLOW_SECONDS)


SCENARIOS = {
    "fake-ok": ok,
    "fake-429": rate_limited,
    "fake-500": server_error,
    "fake-not-json": not_json,
    "fake-timeout": timeout,
    "fake-slow-first-token": slow_first_token,
}
