"""What each fake model does. To add a failure, write a function and list it below.

"Connection refused" is not here on purpose: once this code is running, the
connection has already been accepted. To see it, call a port nobody listens on.
"""

import asyncio
import json
import os
from collections import Counter

from fastapi.responses import HTMLResponse, StreamingResponse

from app.replies import WORDS, ChatRequest, count_usage, error, reply, sse, stream, text_of

HANG_SECONDS = float(os.getenv("FAKE_HANG_SECONDS", "60"))
SLOW_SECONDS = float(os.getenv("FAKE_SLOW_SECONDS", "3"))


async def ok(req: ChatRequest):
    return await reply(req)


async def echo(req: ChatRequest):
    """Repeats the last message, and prints it, so you can see what really arrived here.

    A stream sends 4 characters at a time, so it cuts words and numbers in two.
    """
    text = text_of(req.messages[-1].get("content"))
    print(f"fake-echo received: {text}", flush=True)
    return await reply(req, whole=[text[i:i + 4] for i in range(0, len(text), 4)])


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


async def midstream_error(req: ChatRequest):
    """Streaming: three words, then an error event. The status was already 200."""
    if not req.stream:
        return await server_error(req)

    async def broken():
        async for event in first_words(req):
            yield event
        yield sse({"error": {"message": "The server had an error (fake).", "type": "server_error",
                             "param": None, "code": "server_error"}})

    return StreamingResponse(broken(), media_type="text/event-stream")


async def midstream_cut(req: ChatRequest):
    """Streaming: three words, then the connection drops without a goodbye."""
    if not req.stream:
        return await server_error(req)

    async def broken():
        async for event in first_words(req):
            yield event
        raise ConnectionAbortedError("cut on purpose")  # uvicorn closes the connection

    return StreamingResponse(broken(), media_type="text/event-stream")


async def first_words(req: ChatRequest):
    """The opening chunk and three words."""
    events = stream(req, WORDS, "stop", count_usage(req, WORDS), first_token_delay=0)
    for _ in range(4):
        yield await anext(events)
    await events.aclose()


# How often each question has failed so far. Counting per question lets tests that use
# different words run at the same time without disturbing each other.
failures: Counter[str] = Counter()


async def flaky(req: ChatRequest):
    """Fails twice, then works, then starts again."""
    question = json.dumps(req.messages, sort_keys=True)
    if failures[question] < 2:
        failures[question] += 1
        return await server_error(req)
    del failures[question]
    return await reply(req)


SCENARIOS = {
    "fake-ok": ok,
    "fake-echo": echo,
    "fake-429": rate_limited,
    "fake-500": server_error,
    "fake-flaky": flaky,
    "fake-not-json": not_json,
    "fake-midstream-cut": midstream_cut,
    "fake-midstream-error": midstream_error,
    "fake-timeout": timeout,
    "fake-slow-first-token": slow_first_token,
}
