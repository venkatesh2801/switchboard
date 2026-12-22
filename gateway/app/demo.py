"""Lets anybody break a provider and watch what the gateway does about it.

Only the two providers are pretend, and they live in this process. So the demo costs nothing
and can't reach a real provider, not even in live mode. Everything between the question and
them is the code that other requests use: hiding private data, retries, the circuit breaker,
the fallback and streaming.
"""

import asyncio
import time
from collections import deque
from collections.abc import AsyncGenerator, Callable
from decimal import Decimal
from typing import Any

from starlette.datastructures import State

from app.attempts import ask_providers
from app.breaker import Breaker
from app.budget import Price
from app.catalog import ModelAlias
from app.keys import ApiKey
from app.private_data import PrivateData
from app.providers.base import ErrorKind, ProviderError
from app.request_log import RequestRecord
from app.schemas import ChatCompletionRequest
from app.streaming import event, start_stream

Json = dict[str, Any]

MAIN, BACKUP = "main", "backup"
REPLIES = {
    MAIN: (
        "This is the main provider. I am only pretending to be a model, so I can't really answer "
        "“{question}”. The gateway around me is real. Break me and ask again to see it work."
    ),
    BACKUP: (
        "This is the backup provider. The main one is not working, so the gateway sent "
        "“{question}” to me. The app that asked did not have to do anything, and it never saw "
        "an error."
    ),
}
THINKING_SECONDS = 0.3
WORD_SECONDS = 0.045
PRICE = Price(input_usd_per_mtok=Decimal(1), output_usd_per_mtok=Decimal(2))  # an example

# Smaller numbers than the real ones, so that visitors see a pause begin and end.
FAILURES = 3
PAUSE_SECONDS = 15
MOST_VISITORS = 1000

QUESTIONS_A_MINUTE = 120  # from all visitors together, so nobody's address is needed
NOBODY = ApiKey(id=0, requests_per_minute=None, budget_usd=None)  # real keys start at 1

TARGETS = [
    ModelAlias(provider=name, provider_model="pretend", max_output_tokens=200)
    for name in (MAIN, BACKUP)
]


class PretendProvider:
    """Answers with fixed words, or fails if the visitor has broken it."""

    def __init__(self, name: str, broken: bool, tell: Callable[..., None]) -> None:
        self._name = name
        self._broken = broken
        self._tell = tell

    async def stream_chat_completion(self, body: Json) -> AsyncGenerator[Json]:
        question = body["messages"][-1]["content"]
        self._tell("asked", provider=self._name, received=question)
        await asyncio.sleep(THINKING_SECONDS)
        if self._broken:
            self._tell("failed", provider=self._name)
            raise ProviderError(ErrorKind.FAILED, "The visitor broke this provider")

        words = REPLIES[self._name].format(question=question).split(" ")
        for number, word in enumerate(words):
            yield _chunk({"content": word if number == 0 else f" {word}"})
            await asyncio.sleep(WORD_SECONDS)
        yield _chunk({}, "stop")
        # A real provider counts tokens. Words are close enough here.
        usage = {"prompt_tokens": len(question.split()), "completion_tokens": len(words)}
        yield {"choices": [], "usage": usage}


def _chunk(delta: Json, finish_reason: str | None = None) -> Json:
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


class Demo:
    """Each visitor has their own circuit breakers, so nobody breaks the demo for others."""

    def __init__(self, state: State) -> None:
        self._state = state
        self._breakers: dict[str, dict[str, Breaker]] = {}
        self._asked: deque[float] = deque()

    def seconds_until_a_turn(self) -> float:
        """Take a turn and return 0, or return how long to wait for one.

        This is counted here and not in Redis, because a free Redis allows only so many commands
        a month, and strangers could use them all up.
        """
        now = time.monotonic()
        while self._asked and self._asked[0] <= now - 60:
            self._asked.popleft()
        if len(self._asked) >= QUESTIONS_A_MINUTE:
            return self._asked[0] + 60 - now
        self._asked.append(now)
        return 0

    def breakers_of(self, visitor: str) -> dict[str, Breaker]:
        breakers = self._breakers.pop(visitor, None) or {
            name: Breaker(f"demo {name}", FAILURES, PAUSE_SECONDS) for name in (MAIN, BACKUP)
        }
        self._breakers[visitor] = breakers  # at the end, so the first one is the oldest
        if len(self._breakers) > MOST_VISITORS:
            del self._breakers[next(iter(self._breakers))]
        return breakers

    async def answer(
        self, question: str, broken: bool, visitor: str, request_id: str
    ) -> AsyncGenerator[str]:
        """Server-sent events: what the gateway does, then the reply, then what it took."""
        started = time.perf_counter()
        steps: asyncio.Queue[Json | None] = asyncio.Queue()

        def tell(step: str, **details: Any) -> None:
            at_ms = round((time.perf_counter() - started) * 1000)
            steps.put_nowait({"step": step, "at_ms": at_ms} | details)

        breakers = self.breakers_of(visitor)
        main = breakers[MAIN]
        if main.seconds_left:
            tell("skipped", provider=MAIN, seconds_left=main.seconds_left)

        body = ChatCompletionRequest(
            model="demo", messages=[{"role": "user", "content": question}], stream=True
        )
        private = PrivateData()
        if self._state.settings.hide_private_data:
            body = private.hide(body)
        record = RequestRecord(request_id)
        state = State(
            {
                "settings": self._state.settings,
                "budgets": self._state.budgets,
                "breakers": breakers,
                "adapters": {
                    MAIN: PretendProvider(MAIN, broken, tell),
                    BACKUP: PretendProvider(BACKUP, False, tell),
                },
            }
        )
        asking = asyncio.create_task(
            ask_providers(start_stream, state, NOBODY, TARGETS, body, record)
        )
        asking.add_done_callback(lambda _: steps.put_nowait(None))
        try:
            while step := await steps.get():
                yield event(step)
            reply = await asking
            reply.restore_with(private)
            async for text in reply.events():
                yield text
            await reply.close()
        finally:
            asking.cancel()  # does nothing, unless the visitor left early

        tell(
            "finished",
            provider=record.provider,
            first_word_ms=record.first_token_ms,
            input_tokens=record.prompt_tokens,
            output_tokens=record.completion_tokens,
            cost_usd=f"{PRICE.cost(record.prompt_tokens, record.completion_tokens):f}",
            paused_for_seconds=main.seconds_left,
        )
        yield event(steps.get_nowait())
