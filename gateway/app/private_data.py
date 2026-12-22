"""Hides private data from providers, and puts it back into their replies.

Each email address, phone number, Aadhaar number and PAN in a request is swapped for a
placeholder such as [EMAIL_1]. Providers and the cache only see the placeholders. The real
values stay in this process and return to the client in the reply.

It looks for patterns, so it can't find names or street addresses.
"""

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from app.errors import INVALID, GatewayError
from app.schemas import ChatCompletionRequest

Json = dict[str, Any]

PRIVATE = re.compile(
    r"""
    \[ (?P<LOOKALIKE> EMAIL | PHONE | AADHAAR | PAN ) _\d+ \]  # the client wrote it itself
    |
    # A value starts after anything but a letter or a digit. In JSON that is itself inside a
    # text, such as the arguments of a tool call, a line break is a backslash and an n.
    (?: (?<! [A-Za-z0-9\\] ) | (?<= \\[nrt] ) )
    (?:
        (?P<EMAIL>
            (?<! [._%+-] ) [A-Za-z0-9._%+-]+ @ (?: [A-Za-z0-9-]+ \. )+ [A-Za-z]{2,}
        )
        |
        (?<! \d\. )
        (?:
            (?P<PHONE>
                (?: (?:\+|00)? 91 [ \xa0-]? | 0 )?                      # a mobile number in India
                (?:
                    [6-9]\d{9}
                    | [6-9]\d{4} [ \xa0-] \d{5}
                    | [6-9]\d{3} [ \xa0-] \d{6}
                    | [6-9]\d{3} [ \xa0-] \d{3} [ \xa0-] \d{3}
                    | \(? [2-9]\d\d \)? [ \xa0-]? \d{3} [ \xa0-] \d{4}  # also one in the US
                )
                | \(? 0[1-8]\d    \)? [ \xa0-]? \d{4} [ \xa0-]? \d{4}    # a landline in India
                | \(? 0[1-8]\d{2} \)? [ \xa0-]? \d{3} [ \xa0-]? \d{4}
                | \(? 0[1-8]\d{3} \)? [ \xa0-]? \d{6}
                | \+ [1-9] (?: [ \xa0.()-]{0,2} \d ){7,14}              # any country
            )
            | (?P<AADHAAR> [2-9]\d{3} [ \xa0-]? \d{4} [ \xa0-]? \d{4} )
            | (?P<PAN> (?i: [A-Z]{3} [ABCFGHJLPT] [A-Z] \d{4} [A-Z] ) )  # the 4th is a type
        )
        (?! [A-Za-z0-9] | \.\d )
    )
    """,
    re.VERBOSE,
)
PLACEHOLDER = re.compile(r"\[(?:EMAIL|PHONE|AADHAAR|PAN)_\d+\]")

# Not text, so a placeholder there would only break the request.
KEPT_PARTS = ("image_url", "input_audio", "file", "reasoning.encrypted")
KEPT_FIELDS = ("id", "tool_call_id", "signature")


def is_aadhaar(text: str) -> bool:
    """Check the last digit, which follows from the others (the Verhoeff algorithm).

    Only 1 in 10 other numbers with 12 digits passes, so "2024 2025 2026" stays readable.
    """
    check = 0
    digits = [int(character) for character in text if character.isdigit()]
    for position, digit in enumerate(reversed(digits)):
        for _ in range(position % 8):
            digit = (1, 5, 7, 6, 2, 8, 3, 0, 9, 4)[digit]
        if check < 5:
            check = (check + digit) % 5 + (5 if digit >= 5 else 0)
        else:
            check = (check - digit) % 5 + (5 if digit < 5 else 0)
    return check == 0


def with_texts(value: Any, change: Callable[[str], str], kept: bool = False) -> Any:
    """A copy of some JSON with every text changed. kept leaves out what is not real text."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [with_texts(item, change, kept) for item in value]
    if not isinstance(value, dict) or (kept and value.get("type") in KEPT_PARTS):
        return value
    return {
        name: item
        if kept and name in KEPT_FIELDS and isinstance(item, str)
        else with_texts(item, change, kept)
        for name, item in value.items()
    }


class PrivateData:
    """The private values of one request, each with its placeholder."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}  # by placeholder
        self._placeholders: dict[str, str] = {}  # by value
        self._counts: Counter[str] = Counter()

    def hide(self, body: ChatCompletionRequest) -> ChatCompletionRequest:
        try:
            hidden = with_texts(body.model_dump(exclude_unset=True), self._hide_text, kept=True)
        except RecursionError as exc:
            message = "The request has too many lists or objects inside each other"
            raise GatewayError(400, message, INVALID, "invalid_request") from exc
        return ChatCompletionRequest.model_validate(hidden) if self.values else body

    def restore(self, reply: Json) -> Json:
        return with_texts(reply, self.restore_text) if self.values else reply

    def restore_text(self, text: str) -> str:
        return PLACEHOLDER.sub(lambda match: self.values.get(match[0], match[0]), text)

    def _hide_text(self, text: str) -> str:
        return PRIVATE.sub(self._placeholder_for, text)

    def _placeholder_for(self, match: re.Match[str]) -> str:
        value, kind = match[0], match.lastgroup
        if kind == "AADHAAR" and not is_aadhaar(value):
            return value
        if kind == "LOOKALIKE":
            # It gets a placeholder too. Otherwise the reply would show a real value there.
            kind = match[kind]
        if value not in self._placeholders:
            self._counts[kind] += 1
            placeholder = f"[{kind}_{self._counts[kind]}]"
            self._placeholders[value] = placeholder
            self.values[placeholder] = value
        return self._placeholders[value]


class StreamRestorer:
    """Restores a reply that arrives in pieces, which can cut a placeholder in two.

    If a piece ends with what could be the start of a placeholder, that part waits for the
    next piece of the same text.
    """

    def __init__(self, private: PrivateData) -> None:
        self._private = private
        # The place of a text is its path in the chunk, such as (0, "content").
        self._waiting: dict[tuple[Any, ...], str] = {}

    def restore(self, chunk: Json) -> list[Json]:
        """Usually one chunk. More if a text ends while a part of it still waits."""
        if not chunk.get("choices"):
            return [chunk]
        choices, late = [], []
        for choice in chunk["choices"]:
            index, ends = choice.get("index", 0), bool(choice.get("finish_reason"))
            delta = self._restored(choice.get("delta") or {}, (index,), ends)
            choices.append(choice | {"delta": delta})
            if ends:
                places = [place for place in self._waiting if place[0] == index]
                late += [_piece_at(place, self._waiting.pop(place)) for place in places]
        return [chunk | {"choices": some} for some in [*([piece] for piece in late), choices]]

    def _restored(self, value: Any, place: tuple[Any, ...], ends: bool) -> Any:
        if isinstance(value, str):
            return self._restored_text(value, place, ends)
        if isinstance(value, dict):
            return {name: self._restored(v, (*place, name), ends) for name, v in value.items()}
        if isinstance(value, list):  # of tool calls or parts, which can have their own index
            return [
                self._restored(part, (*place, part.get("index", position)), ends)
                if isinstance(part, dict)
                else part
                for position, part in enumerate(value)
            ]
        return value

    def _restored_text(self, text: str, place: tuple[Any, ...], ends: bool) -> str:
        text = self._waiting.pop(place, "") + text
        start = text.rfind("[")
        if start >= 0 and not ends and self._may_go_on(text[start:]):
            self._waiting[place] = text[start:]
            text = text[:start]
        return self._private.restore_text(text)

    def _may_go_on(self, end: str) -> bool:
        placeholders = self._private.values
        return end not in placeholders and any(p.startswith(end) for p in placeholders)


def _piece_at(place: tuple[Any, ...], text: str) -> Json:
    """A choice with nothing but this text at this place."""
    index, *path = place
    delta: Any = text
    for step in reversed(path):
        delta = {step: delta} if isinstance(step, str) else [{"index": step} | delta]
    return {"index": index, "delta": delta, "finish_reason": None}
