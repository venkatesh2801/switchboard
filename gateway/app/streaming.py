"""Streams a reply, and decides how late a switch to another provider is still safe.

Once the client has the first piece of the reply, another provider can't continue it: the
two would not fit together. So everything a provider sends is kept back until its first
real output. A failure before that is a normal failed attempt, and the retry and fallback
rules apply. A failure after that ends the stream with an error event.

A status 200 or an opening chunk without text proves nothing yet: a provider can send
those and still fail.
"""

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from typing import Any

from starlette.datastructures import State
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.attempts import Call
from app.catalog import ModelAlias
from app.errors import describe
from app.keys import ApiKey
from app.private_data import PrivateData, StreamRestorer
from app.providers.base import ErrorKind, ProviderError
from app.request_log import RequestRecord
from app.schemas import ChatCompletionRequest
from app.whole_reply import ReplyCollector, as_chunks

Chunk = dict[str, Any]
Save = Callable[[dict[str, Any]], Awaitable[None]]

# "reasoning" and "reasoning_content" are what a model thinks before it answers.
OUTPUT_FIELDS = ("content", "reasoning", "reasoning_content", "tool_calls", "refusal")
DONE = "data: [DONE]\n\n"


def has_output(chunk: Chunk) -> bool:
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        if choice.get("finish_reason") or any(delta.get(field) for field in OUTPUT_FIELDS):
            return True
    return False


def event(payload: Any) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def stream_options(body: ChatCompletionRequest) -> dict[str, Any]:
    options = (body.model_extra or {}).get("stream_options")
    return options if isinstance(options, dict) else {}


def for_client(chunk: Chunk, wants_usage: bool) -> str:
    """The event to send, without token counts that the client did not ask for."""
    if not wants_usage and "usage" in chunk:
        if chunk["usage"] and not chunk.get("choices"):
            return ""  # this chunk exists only for its token counts
        chunk = {name: value for name, value in chunk.items() if name != "usage"}
    return event(chunk)


async def start_stream(
    state: State,
    key: ApiKey,
    target: ModelAlias,
    body: ChatCompletionRequest,
    record: RequestRecord,
) -> "ReplyStream":
    """Call one provider once, and return when its reply has really started."""
    provider_body = body.to_provider_body(target.provider_model)
    options = stream_options(body)
    # Always ask for the token counts, because the cost depends on them.
    provider_body["stream_options"] = options | {"include_usage": True}

    call = await Call.begin(state, key, target, provider_body, record)
    chunks = state.adapters[target.provider].stream_chat_completion(provider_body)
    held_back: list[Chunk] = []
    try:
        async with asyncio.timeout(state.settings.first_token_timeout_seconds):
            async for chunk in chunks:
                held_back.append(chunk)
                if has_output(chunk):
                    break
            else:
                raise ProviderError(
                    ErrorKind.FAILED, "The provider sent an empty reply", may_have_cost=True
                )
    except TimeoutError as exc:
        error = ProviderError(
            ErrorKind.TIMEOUT, "The provider took too long to start", may_have_cost=True
        )
        await call.fail(error)
        raise error from exc
    except ProviderError as error:
        await call.fail(error)
        raise
    finally:
        if not (held_back and has_output(held_back[-1])):
            await chunks.aclose()

    await call.breaker.answers()
    record.first_token_ms = round((time.perf_counter() - record.started) * 1000)
    return ReplyStream(
        call,
        held_back,
        chunks,
        wants_usage=bool(options.get("include_usage")),
        seconds_left=state.settings.stream_timeout_seconds,
    )


class ReplyStream:
    """A reply that has started, so it can no longer switch to another provider."""

    def __init__(
        self,
        call: Call,
        held_back: list[Chunk],
        chunks: AsyncGenerator[Chunk],
        wants_usage: bool,
        seconds_left: float,
    ) -> None:
        self._record = call.record
        self._call = call
        self._held_back = held_back
        self._chunks = chunks
        self._wants_usage = wants_usage
        self._ends_at = asyncio.get_running_loop().time() + seconds_left
        self._usage: Chunk = {}
        self._complete = False
        self._error: ProviderError | None = None
        self._collector: ReplyCollector | None = None
        self._save: Save | None = None
        self._restorer: StreamRestorer | None = None

    def save_with(self, save: Save) -> None:
        """Call this before the stream begins. Only a finished reply is saved."""
        self._collector = ReplyCollector()
        self._save = save

    def restore_with(self, private: PrivateData) -> None:
        """Call this before the stream begins. The saved reply keeps the placeholders."""
        if private.values:
            self._restorer = StreamRestorer(private)

    async def events(self) -> AsyncGenerator[str]:
        """What the client receives."""
        try:
            for chunk in self._held_back:
                if text := self._pass_on(chunk):
                    yield text
            while True:
                try:
                    async with asyncio.timeout_at(self._ends_at):
                        chunk = await anext(self._chunks)
                except StopAsyncIteration:
                    break
                except TimeoutError as exc:
                    raise ProviderError(ErrorKind.TIMEOUT, "The reply took too long") from exc
                if text := self._pass_on(chunk):
                    yield text
        except ProviderError as error:
            self._error = error
            # No [DONE] after this, so no client can mistake half a reply for a whole one.
            yield event({"error": describe(error).body})
            return
        self._complete = True
        # Before [DONE], so a client that asks again at once finds the saved reply.
        if self._save and self._collector and (reply := self._collector.whole_reply()):
            await self._save(reply)
        yield DONE

    def _pass_on(self, chunk: Chunk) -> str:
        if chunk.get("usage"):
            self._usage = chunk
        if self._collector:
            self._collector.add(chunk)
        chunks = self._restorer.restore(chunk) if self._restorer else [chunk]
        return "".join(for_client(chunk, self._wants_usage) for chunk in chunks)

    async def close(self) -> None:
        """Let go of the provider and settle the budget, however the stream ended."""
        await self._chunks.aclose()
        if self._complete:
            await self._call.succeed(self._usage)
        elif self._error:
            await self._call.fail(self._error, may_have_cost=True)
            self._record.error_code = self._call.attempt.error_code
        else:
            # The provider may still finish the reply and charge for it.
            await self._call.abandon()
            self._record.error_code = "client_disconnected"


async def replay(reply: dict[str, Any], wants_usage: bool) -> AsyncGenerator[str]:
    """A saved reply in the form of a stream."""
    for chunk in as_chunks(reply):
        if text := for_client(chunk, wants_usage):
            yield text
    yield DONE


class EventStreamResponse(StreamingResponse):
    def __init__(self, events: AsyncGenerator[str]) -> None:
        # The second header stops proxies such as nginx from collecting the words first.
        headers = {"cache-control": "no-cache", "x-accel-buffering": "no"}
        super().__init__(events, headers=headers, media_type="text/event-stream")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with suppress(ClientDisconnect):
            await super().__call__(scope, receive, send)


class ChatStreamResponse(EventStreamResponse):
    def __init__(self, reply: ReplyStream) -> None:
        super().__init__(reply.events())
        self._reply = reply

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Not inside events(): when the client leaves, that code is cancelled, and so
            # would be every wait in its own clean-up.
            await self._reply.close()
