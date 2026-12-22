"""Requests, replies, streams and errors in OpenAI's shape."""

import asyncio
import json
import os
import time
import uuid
from typing import Any

from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

# The pieces of a stream. Together they are the whole reply.
WORDS = ["This", " is", " a", " fixed", " ten", " word", " reply", " from", " the", " fake."]
TOKEN_GAP_SECONDS = float(os.getenv("FAKE_TOKEN_GAP_SECONDS", "0.05"))


class ChatRequest(BaseModel):
    # Only the fields this server uses. Pydantic ignores the rest (temperature
    # and so on), so any OpenAI client can call it.
    model: str
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool | None = False
    stream_options: dict[str, Any] | None = None
    max_completion_tokens: int | None = Field(default=None, ge=1)
    max_tokens: int | None = Field(default=None, ge=1)  # older name for the same limit


def error(status: int, message: str, type_: str, code: str,
          param: str | None = None, headers: dict[str, str] | None = None) -> JSONResponse:
    body = {"error": {"message": message, "type": type_, "param": param, "code": code}}
    return JSONResponse(body, status_code=status, headers=headers)


async def reply(req: ChatRequest, first_token_delay: float = 0, whole: list[str] = WORDS):
    limit = req.max_completion_tokens or req.max_tokens or len(whole)
    words = whole[:limit]
    finish_reason = "stop" if words == whole else "length"
    usage = count_usage(req, words)

    if req.stream:
        return StreamingResponse(stream(req, words, finish_reason, usage, first_token_delay),
                                 media_type="text/event-stream")

    # Without streaming there is no "first token" to see: the whole reply is late.
    await asyncio.sleep(first_token_delay)
    return {
        "id": new_id(),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": req.model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "".join(words)},
            "finish_reason": finish_reason,
        }],
        "usage": usage,
    }


async def stream(req: ChatRequest, words: list[str], finish_reason: str,
                 usage: dict[str, int], first_token_delay: float):
    """Yield the reply as server-sent events, one word per chunk."""
    include_usage = bool((req.stream_options or {}).get("include_usage"))
    base = {"id": new_id(), "object": "chat.completion.chunk",
            "created": int(time.time()), "model": req.model}
    if include_usage:
        base["usage"] = None  # OpenAI sends null here until the last chunk

    def chunk(delta: dict[str, str], finish: str | None = None) -> str:
        return sse({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    # The status line and headers go out before this generator runs, so the
    # client already has a 200 while it waits here.
    await asyncio.sleep(first_token_delay)

    yield chunk({"role": "assistant", "content": ""})
    for word in words:
        yield chunk({"content": word})
        await asyncio.sleep(TOKEN_GAP_SECONDS)
    yield chunk({}, finish_reason)
    if include_usage:
        yield sse({**base, "choices": [], "usage": usage})
    yield "data: [DONE]\n\n"


def sse(payload: dict[str, Any]) -> str:
    # The blank line ends the event. Without it the client keeps waiting.
    return f"data: {json.dumps(payload)}\n\n"


def new_id() -> str:
    return f"chatcmpl-fake-{uuid.uuid4().hex[:12]}"


def count_usage(req: ChatRequest, words: list[str]) -> dict[str, int]:
    """Counts words, not real tokens, so tests can state the exact expected cost."""
    prompt = sum(len(text_of(m.get("content")).split()) for m in req.messages)
    return {"prompt_tokens": prompt, "completion_tokens": len(words),
            "total_tokens": prompt + len(words)}


def text_of(content: Any) -> str:
    """Message content is a string, or a list of parts such as {"type": "text", "text": ...}."""
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""
