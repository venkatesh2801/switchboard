"""Turns a streamed reply into a whole one, and back.

The cache keeps every reply in one form, the whole one. So a reply saved from a stream can
also answer a request without streaming, and the other way round.
"""

import re
from collections.abc import Iterator
from itertools import groupby
from typing import Any

Json = dict[str, Any]

TOP_FIELDS = ("id", "created", "model", "provider", "service_tier", "system_fingerprint")
TEXT_FIELDS = ("reasoning", "reasoning_content", "content", "refusal")
# "channel" is Groq's note on which kind of text a piece holds. A whole reply doesn't have it.
KNOWN_FIELDS = {"role", "tool_calls", "reasoning_details", "channel", *TEXT_FIELDS}
WORD = re.compile(r"\s*\S+|\s+")


class CannotCollect(Exception):
    """The stream holds something that this code doesn't know how to join."""


# All but the first mean that a field has a shape nobody expected.
NOT_JOINABLE = (CannotCollect, AttributeError, KeyError, TypeError, ValueError)


class ReplyCollector:
    """Puts the pieces of a stream together while they pass by."""

    def __init__(self) -> None:
        self._top: Json = {}
        self._usage: Json | None = None
        self._choices: dict[int, _Choice] = {}
        self._failed = False

    def add(self, chunk: Json) -> None:
        if self._failed:
            return
        try:
            self._add(chunk)
        except NOT_JOINABLE:
            # Only saving becomes impossible. The client still gets its stream.
            self._failed = True

    def _add(self, chunk: Json) -> None:
        for name in TOP_FIELDS:
            if chunk.get(name) is not None:
                self._top.setdefault(name, chunk[name])
        self._usage = chunk.get("usage") or self._usage
        for choice in chunk.get("choices") or []:
            self._choices.setdefault(choice["index"], _Choice()).add(choice)

    def whole_reply(self) -> Json | None:
        """None if a part of the stream could not be understood."""
        if self._failed:
            return None
        try:
            choices = [choice.whole(index) for index, choice in sorted(self._choices.items())]
        except NOT_JOINABLE:
            return None
        reply = self._top | {"object": "chat.completion", "choices": choices}
        return reply | {"usage": self._usage} if self._usage else reply


class _Choice:
    def __init__(self) -> None:
        self._texts: dict[str, list[str]] = {}
        self._tool_calls: dict[int, _ToolCall] = {}
        self._reasoning_details: list[Json] = []
        self._finish_reason: str | None = None

    def add(self, choice: Json) -> None:
        delta = choice.get("delta") or {}
        if choice.get("logprobs") or any(delta[name] for name in delta.keys() - KNOWN_FIELDS):
            raise CannotCollect
        for name in TEXT_FIELDS:
            if delta.get(name) is not None:
                self._texts.setdefault(name, []).append(delta[name])
        for part in delta.get("tool_calls") or []:
            self._tool_calls.setdefault(part["index"], _ToolCall()).add(part)
        self._reasoning_details += [dict(part) for part in delta.get("reasoning_details") or []]
        self._finish_reason = choice.get("finish_reason") or self._finish_reason

    def whole(self, index: int) -> Json:
        texts = {name: "".join(pieces) for name, pieces in self._texts.items()}
        message = {"role": "assistant", "content": None} | texts
        if self._tool_calls:
            message["content"] = message["content"] or None
            message["tool_calls"] = [call.whole() for _, call in sorted(self._tool_calls.items())]
        if self._reasoning_details:
            message["reasoning_details"] = _joined_details(self._reasoning_details)
        return {
            "index": index,
            "message": message,
            "logprobs": None,
            "finish_reason": self._finish_reason,
        }


def _joined_details(parts: list[Json]) -> list[Json]:
    """OpenRouter's reasoning blocks. Pieces of one block follow each other.

    https://openrouter.ai/docs/guides/best-practices/reasoning-tokens
    """
    details = []
    for _, group in groupby(parts, key=lambda part: (part.get("type"), part.get("index"))):
        pieces = list(group)
        detail: Json = {}
        for piece in pieces:
            detail |= {name: value for name, value in piece.items() if value is not None}
        for name in {"text", "summary"} & detail.keys():
            detail[name] = "".join(piece.get(name) or "" for piece in pieces)
        details.append(detail)
    return details


class _ToolCall:
    """The first piece has the id and the name. The arguments come in many pieces."""

    def __init__(self) -> None:
        self._id: str | None = None
        self._name: str | None = None
        self._arguments: list[str] = []

    def add(self, part: Json) -> None:
        function = part.get("function") or {}
        known = part.get("type") in (None, "function")
        if not known or part.keys() - {"index", "id", "type", "function"}:
            raise CannotCollect
        self._id = self._id or part.get("id")
        self._name = self._name or function.get("name")
        self._arguments.append(function.get("arguments") or "")

    def whole(self) -> Json:
        function = {"name": self._name, "arguments": "".join(self._arguments)}
        return {"id": self._id, "type": "function", "function": function}


def as_chunks(reply: Json) -> Iterator[Json]:
    """The chunks a provider could have sent for this reply, one word at a time."""
    base = {name: reply[name] for name in TOP_FIELDS if name in reply}
    base |= {"object": "chat.completion.chunk", "usage": None}

    for choice in reply["choices"]:
        for delta in _deltas(choice["message"]):
            yield base | {"choices": [_piece(choice, delta)]}
        end = _piece(choice, {}, choice["finish_reason"])
        if choice.get("logprobs"):
            end["logprobs"] = choice["logprobs"]
        yield base | {"choices": [end]}
    if reply.get("usage"):
        yield base | {"choices": [], "usage": reply["usage"]}


def _piece(choice: Json, delta: Json, finish_reason: str | None = None) -> Json:
    return {"index": choice.get("index", 0), "delta": delta, "finish_reason": finish_reason}


def _deltas(message: Json) -> Iterator[Json]:
    yield {"role": message.get("role", "assistant"), "content": ""}
    for name in TEXT_FIELDS:
        for word in WORD.findall(message.get(name) or ""):
            yield {name: word}
    if calls := message.get("tool_calls"):
        yield {"tool_calls": [{"index": index} | call for index, call in enumerate(calls)]}
    rest = {
        name: value
        for name, value in message.items()
        if value and name not in {"role", "tool_calls", *TEXT_FIELDS}
    }
    if rest:
        yield rest
