"""When a stream may still switch to another provider, and how each ending is settled."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import attempts
from app.attempts import ask_providers
from app.breaker import Breaker
from app.catalog import ModelAlias
from app.providers.base import ErrorKind, ProviderError
from app.request_log import RequestRecord
from app.schemas import ChatCompletionRequest
from app.streaming import ChatStreamResponse, has_output, start_stream

BODY = ChatCompletionRequest(
    model="alias", messages=[{"role": "user", "content": "hi"}], stream=True
)


def chunk(finish_reason=None, **delta):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


ROLE = chunk(role="assistant", content="")
HELLO, BACK, END = chunk(content="hello"), chunk(content=" back"), chunk(finish_reason="stop")
USAGE = {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
BROKEN = ProviderError(ErrorKind.TIMEOUT, "too slow", may_have_cost=True)
HANG = "hang"


class Provider:
    """Sends the listed chunks. An error in the list is raised, and HANG waits for ever."""

    def __init__(self, *script):
        self.script = script
        self.calls = 0
        self.open = 0

    async def stream_chat_completion(self, body):
        self.calls += 1
        self.open += 1
        try:
            for step in self.script:
                if step is HANG:
                    await asyncio.Event().wait()
                if isinstance(step, Exception):
                    raise step
                yield step
        finally:
            self.open -= 1


class Budgets:
    def __init__(self):
        self.settled = []

    async def hold(self, key, target, body):
        return target.provider

    async def settle(self, hold, input_tokens, output_tokens):
        await asyncio.sleep(0)  # like a real query, this would fail in a cancelled task
        self.settled.append((hold, input_tokens, output_tokens))


class Client:
    """The web server's side of a response. It can hang up after a number of events."""

    def __init__(self, hangs_up_after=None):
        self.hangs_up_after = hangs_up_after
        self.gone = asyncio.Event()
        self.status = None
        self.events = []
        if hangs_up_after == 0:
            self.gone.set()

    async def receive(self):
        await self.gone.wait()
        return {"type": "http.disconnect"}

    async def send(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif message["body"]:
            self.events.append(message["body"].decode().removeprefix("data: ").strip())
            if len(self.events) == self.hangs_up_after:
                self.gone.set()

    @property
    def text(self):
        chunks = [json.loads(event) for event in self.events if event != "[DONE]"]
        choices = [choice for chunk in chunks for choice in chunk.get("choices", [])]
        return "".join(choice["delta"].get("content", "") for choice in choices)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def sleep(seconds):
        pass

    monkeypatch.setattr(attempts, "sleep", sleep)


async def ask(
    *providers, client=None, first_token_timeout=5, stream_timeout=5, breakers=None, saved=None
):
    names = [f"p{i}" for i in range(len(providers))]
    record = RequestRecord(request_id="r")
    budgets = Budgets()
    state = SimpleNamespace(
        adapters=dict(zip(names, providers, strict=True)),
        budgets=budgets,
        breakers=breakers or {name: Breaker(name, 0, 30) for name in names},
        settings=SimpleNamespace(
            max_retries=2,
            retry_window_seconds=60,
            first_token_timeout_seconds=first_token_timeout,
            stream_timeout_seconds=stream_timeout,
        ),
    )
    targets = [ModelAlias(provider=name, provider_model="m", max_output_tokens=1) for name in names]
    client = client or Client()
    reply = await ask_providers(start_stream, state, None, targets, BODY, record)
    if saved is not None:

        async def save(whole_reply):
            await asyncio.sleep(0)
            saved.append(whole_reply)

        reply.save_with(save)
    scope = {"type": "http", "asgi": {"spec_version": "2.3"}}  # what uvicorn says
    await ChatStreamResponse(reply)(scope, client.receive, client.send)
    assert [provider.open for provider in providers] == [0] * len(providers)
    return client, record, budgets.settled


async def test_a_whole_reply():
    client, record, settled = await ask(Provider(ROLE, HELLO, BACK, END, USAGE))
    assert (client.status, client.text, client.events[-1]) == (200, "hello back", "[DONE]")
    assert settled == [("p0", 1, 2)]
    assert record.error_code is None


@pytest.mark.parametrize(
    "script",
    [[BROKEN], [ROLE, BROKEN], [ROLE], []],
    ids=["at-once", "after-the-opening-chunk", "only-an-opening-chunk", "nothing"],
)
async def test_before_the_first_word_another_provider_takes_over(script):
    client, record, settled = await ask(Provider(*script), Provider(ROLE, HELLO, END, USAGE))
    assert (client.text, client.events[-1]) == ("hello", "[DONE]")
    assert (record.provider, record.fell_back) == ("p1", True)
    assert settled[0] == ("p0", None, None)
    assert settled[-1] == ("p1", 1, 2)


async def test_a_provider_that_opens_the_stream_and_hangs_is_replaced():
    client, record, _ = await ask(
        Provider(ROLE, HANG), Provider(HELLO, END, USAGE), first_token_timeout=0.05
    )
    assert client.text == "hello"
    assert [attempt.error_code for attempt in record.attempts] == ["provider_timeout", None]


async def test_after_the_first_word_nobody_takes_over():
    second = Provider(HELLO, END, USAGE)
    client, record, settled = await ask(Provider(ROLE, HELLO, BROKEN), second)
    assert (client.text, second.calls) == ("hello", 0)
    assert json.loads(client.events[-1])["error"]["code"] == "provider_timeout"
    assert "[DONE]" not in client.events
    assert record.error_code == record.attempts[0].error_code == "provider_timeout"
    assert settled == [("p0", None, None)]


async def test_a_reply_that_never_ends_is_stopped():
    client, record, settled = await ask(Provider(HELLO, HANG), stream_timeout=0.05)
    assert json.loads(client.events[-1])["error"]["code"] == "provider_timeout"
    assert record.error_code == "provider_timeout"
    assert settled == [("p0", None, None)]


@pytest.mark.parametrize("hangs_up_after", [0, 1, 2])
async def test_when_the_client_leaves_the_provider_is_let_go(hangs_up_after):
    client = Client(hangs_up_after)
    async with asyncio.timeout(1):
        _, record, settled = await ask(Provider(ROLE, HELLO, HANG), client=client)
    assert settled == [("p0", None, None)]  # the provider may still charge for all of it
    assert record.error_code == "client_disconnected"
    assert record.attempts[0].error_code is None  # not the provider's fault


@pytest.mark.parametrize(
    ("piece", "expected"),
    [
        (ROLE, False),
        ({"choices": []}, False),
        (USAGE, False),
        (HELLO, True),
        (END, True),
        (chunk(reasoning="hmm"), True),
        (chunk(tool_calls=[{"index": 0}]), True),
    ],
)
def test_what_counts_as_real_output(piece, expected):
    assert has_output(piece) is expected


async def test_only_a_finished_reply_is_saved():
    saved = []
    await ask(Provider(ROLE, HELLO, BROKEN), saved=saved)
    await ask(Provider(HELLO, HANG), stream_timeout=0.05, saved=saved)
    await ask(Provider(ROLE, HELLO, HANG), client=Client(hangs_up_after=2), saved=saved)
    assert saved == []
    await ask(Provider(ROLE, HELLO, BACK, END, USAGE), saved=saved)
    [reply] = saved
    assert reply["choices"][0]["message"]["content"] == "hello back"
    assert reply["usage"] == USAGE["usage"]


async def test_a_stream_ends_the_pause_with_its_first_word():
    """A long reply must not keep everybody else waiting until its end."""
    breaker = Breaker("p0", 1, pause_seconds=0.01)
    await breaker.failed(ErrorKind.TIMEOUT)
    await asyncio.sleep(0.02)
    seen = []

    class Watching(Client):
        async def send(self, message):
            seen.append(breaker.status)
            await super().send(message)

    await ask(Provider(HELLO, END, USAGE), client=Watching(), breakers={"p0": breaker})
    assert set(seen) == {"ok"}


async def test_streams_that_keep_breaking_pause_the_provider():
    breakers = {"p0": Breaker("p0", 2, 30)}
    for _ in range(2):
        await ask(Provider(HELLO, BROKEN), breakers=breakers)
    assert breakers["p0"].status == "paused"


async def test_a_client_that_leaves_says_nothing_about_the_provider():
    breakers = {"p0": Breaker("p0", 1, 30)}
    await ask(Provider(HELLO, HANG), client=Client(hangs_up_after=1), breakers=breakers)
    assert (breakers["p0"].status, breakers["p0"].failures) == ("ok", 0)
