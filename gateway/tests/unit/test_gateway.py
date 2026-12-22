"""The gateway's HTTP surface, driven by the real OpenAI SDK with a stub adapter."""

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import httpx
import httpx2  # the OpenAI SDK's client library, a separate package from httpx
import openai
import pytest
from pydantic import SecretStr
from redis.exceptions import ConnectionError as RedisConnectionError

from app.breaker import Breaker
from app.cache import ResponseCache
from app.catalog import catalog_for
from app.db import DatabaseUnavailable
from app.errors import GatewayError
from app.keys import ApiKey
from app.main import app, build_adapter
from app.providers.base import ErrorKind, ProviderError
from app.rate_limit import Decision
from app.settings import ProviderMode

AUTH = {"Authorization": "Bearer good-key"}
MESSAGES = [{"role": "user", "content": "hello"}]
NESTED = {}
for _ in range(1500):
    NESTED = {"content": NESTED}


class StubAdapter:
    def __init__(self):
        self.result = None
        self.seen = None
        self.calls = 0
        self.fails_midway = False

    async def chat_completion(self, body):
        self.seen = body
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def stream_chat_completion(self, body):
        """The same reply in pieces: the role, each word, the end, and the token counts."""
        completion = await self.chat_completion(body)
        for delta in [{"role": "assistant", "content": ""}, {"content": "hello"}]:
            yield chunk(delta)
        if self.fails_midway:
            raise ProviderError(ErrorKind.FAILED, "it broke midway", may_have_cost=True)
        yield chunk({"content": " back"})
        yield chunk({}, finish_reason="stop")
        yield {"id": "c", "choices": [], "usage": completion["usage"]}


def chunk(delta, finish_reason=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
    return {"id": "c", "object": "chat.completion.chunk", "choices": [choice], "usage": None}


class StubKeys:
    async def verify(self, key):
        if key == "db-down":
            raise DatabaseUnavailable("refused")
        if key == "limited-key":
            return ApiKey(id=8, requests_per_minute=2, budget_usd=None)
        if key != "good-key":
            return None
        return ApiKey(id=7, requests_per_minute=None, budget_usd=None)


class StubRateLimiter:
    """Allows two requests. A key without a limit must never get here."""

    def __init__(self):
        self.used = 0
        self.broken = False

    async def check(self, key_id, limit, request_id):
        if self.broken:
            raise RedisConnectionError("refused")
        assert (key_id, limit) == (8, 2)
        self.used += 1
        if self.used > limit:
            return Decision(allowed=False, remaining=0, retry_after_seconds=41.2)
        return Decision(allowed=True, remaining=limit - self.used, retry_after_seconds=0)


class StubRedis:
    def __init__(self):
        self.saved = {}
        self.broken = False

    async def get(self, key):
        if self.broken:
            raise RedisConnectionError("refused")
        return self.saved.get(key)

    async def set(self, key, value, ex):
        if self.broken:
            raise RedisConnectionError("refused")
        self.saved[key] = value


class StubBudgets:
    def __init__(self):
        self.refusal = None
        self.settled = []

    async def hold(self, key, alias, body):
        if self.refusal:
            raise self.refusal
        return "the hold"

    async def settle(self, hold, input_tokens, output_tokens):
        self.settled.append((hold, input_tokens, output_tokens))


class StubRequestLog:
    def __init__(self):
        self.records = []

    def write_soon(self, record):
        self.records.append(record)

    async def drain(self):
        pass


@pytest.fixture
async def stub(completion, monkeypatch):
    @asynccontextmanager
    async def nothing(*args):
        yield Mock()

    monkeypatch.setattr("app.main.open_database", nothing)
    monkeypatch.setattr("app.main.open_redis", nothing)
    monkeypatch.setattr("app.attempts.sleep", AsyncMock())
    monkeypatch.setenv("DATABASE_URL", "unused")
    monkeypatch.setenv("REDIS_URL", "unused")
    monkeypatch.setenv("ADMIN_TOKEN", "an-admin-token-for-tests")
    async with app.router.lifespan_context(app):
        app.state.keys = StubKeys()
        app.state.budgets = StubBudgets()
        app.state.breakers = {name: Breaker(name, 5, 30) for name in app.state.breakers}
        app.state.cache = ResponseCache(StubRedis(), ttl_seconds=60)
        app.state.rate_limiter = StubRateLimiter()
        app.state.request_log = StubRequestLog()
        adapter = StubAdapter()
        adapter.result = completion
        app.state.adapters["fake"] = adapter
        yield adapter


@pytest.fixture
async def http(stub):
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://gateway", headers=AUTH
    ) as client:
        yield client


@pytest.fixture
def sdk(http):
    # The SDK retries 429 and 5xx twice by default, which would hide failures here.
    return openai.AsyncOpenAI(
        base_url="http://gateway/v1", api_key="good-key", http_client=http, max_retries=0
    )


async def test_sdk_gets_a_reply(sdk):
    raw = await sdk.chat.completions.with_raw_response.create(model="fake-ok", messages=MESSAGES)
    reply = raw.parse()
    assert reply.choices[0].message.content == "hello back"
    assert reply.usage.total_tokens == 3
    assert raw.headers["x-switchboard-provider"] == "fake"
    assert raw.headers["x-request-id"]


async def test_each_request_gets_its_own_id(http):
    first, second = await http.get("/health"), await http.get("/health")
    assert first.headers["x-request-id"] != second.headers["x-request-id"]


async def test_body_passes_through_with_the_alias_swapped(http, stub):
    app.state.catalog.models["my-alias"] = app.state.catalog.models["fake-ok"]
    sent = {"model": "my-alias", "messages": MESSAGES, "temperature": 0, "new_field": {"a": None}}
    await http.post("/v1/chat/completions", json=sent)
    assert stub.seen == sent | {"model": "fake-ok"}


async def test_unknown_model(sdk, stub):
    with pytest.raises(openai.NotFoundError) as caught:
        await sdk.chat.completions.create(model="gpt-typo", messages=MESSAGES)
    assert caught.value.code == "model_not_found"
    assert stub.seen is None


@pytest.mark.parametrize(
    ("kwargs", "param"),
    [
        ({"json": {"messages": MESSAGES}}, "model"),
        ({"json": {"model": "fake-ok", "messages": []}}, "messages"),
        ({"content": "{oops", "headers": {"content-type": "application/json"}}, None),
        ({"json": {"model": "fake-ok", "messages": [NESTED]}}, None),
    ],
    ids=["no-model", "no-messages", "not-json", "nested-too-deeply"],
)
async def test_bad_requests_get_openai_errors(http, kwargs, param):
    response = await http.post("/v1/chat/completions", **kwargs)
    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["type"], error["code"]) == ("invalid_request_error", "invalid_request")
    assert error["param"] == param


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        (ErrorKind.INVALID_REQUEST, 400, "their_code"),
        (ErrorKind.AUTH_FAILED, 502, "provider_auth_failed"),
        (ErrorKind.RATE_LIMITED, 429, "provider_rate_limited"),
        (ErrorKind.TIMEOUT, 504, "provider_timeout"),
        (ErrorKind.UNREACHABLE, 502, "provider_unreachable"),
        (ErrorKind.OVERLOADED, 503, "gateway_overloaded"),
        (ErrorKind.FAILED, 502, "provider_error"),
    ],
)
async def test_provider_errors_reach_the_sdk(sdk, stub, kind, status, code):
    stub.result = ProviderError(kind, "it broke", code="their_code")
    with pytest.raises(openai.APIStatusError) as caught:
        await sdk.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert (caught.value.status_code, caught.value.code) == (status, code)
    assert caught.value.response.headers["x-switchboard-provider"] == "fake"


async def test_a_rejected_provider_key_is_not_shown_to_the_client(http, stub):
    stub.result = ProviderError(ErrorKind.AUTH_FAILED, "Incorrect API key: sk-abc")
    response = await http.post(
        "/v1/chat/completions", json={"model": "fake-ok", "messages": MESSAGES}
    )
    assert "sk-abc" not in response.text


async def test_a_gateway_bug_hides_its_details(http, stub):
    stub.result = RuntimeError("secret detail")
    response = await http.post(
        "/v1/chat/completions", json={"model": "fake-ok", "messages": MESSAGES}
    )
    assert response.status_code == 500
    assert "secret detail" not in response.text
    assert response.json()["error"]["type"] == "api_error"
    assert response.headers["x-request-id"]


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Basic good-key", "good-key"])
async def test_no_valid_key_means_no_call(http, stub, header):
    http.headers.pop("Authorization")
    headers = {"Authorization": header} if header else {}
    response = await http.post(
        "/v1/chat/completions", json={"model": "fake-ok", "messages": MESSAGES}, headers=headers
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert stub.seen is None


async def test_a_database_outage_is_not_blamed_on_the_key(http, stub):
    response = await http.post(
        "/v1/chat/completions",
        json={"model": "fake-ok", "messages": MESSAGES},
        headers={"Authorization": "Bearer db-down"},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"


async def test_models_are_listed(sdk):
    names = [model.id async for model in sdk.models.list()]
    assert "fake-ok" in names


async def test_admin_routes_refuse_a_client_key(http):
    response = await http.get("/admin/keys")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_admin_token"


async def test_health_reports_the_provider_mode(http):
    assert (await http.get("/health")).json() == {"status": "ok", "provider_mode": "fake"}


async def test_a_success_is_logged(sdk):
    raw = await sdk.chat.completions.with_raw_response.create(model="fake-ok", messages=MESSAGES)
    [record] = app.state.request_log.records
    assert record.request_id == raw.headers["x-request-id"]
    assert (record.api_key_id, record.requested_model) == (7, "fake-ok")
    assert (record.provider, record.provider_model) == ("fake", "fake-ok")
    assert (record.status_code, record.error_code) == (200, None)
    assert (record.prompt_tokens, record.completion_tokens) == (1, 2)


@pytest.mark.parametrize(
    ("model", "result", "key", "expected"),
    [
        ("fake-ok", None, "wrong", (401, "invalid_api_key", None, None)),
        ("typo\x00", None, "good-key", (404, "model_not_found", 7, "typo")),
        (
            "fake-ok",
            ProviderError(ErrorKind.TIMEOUT, "slow"),
            "good-key",
            (504, "provider_timeout", 7, "fake-ok"),
        ),
        ("fake-ok", RuntimeError("bug"), "good-key", (500, "internal_error", 7, "fake-ok")),
    ],
    ids=["bad-key", "unknown-model", "provider-error", "gateway-bug"],
)
async def test_failures_are_logged_too(http, stub, model, result, key, expected):
    stub.result = result or stub.result
    await http.post(
        "/v1/chat/completions",
        json={"model": model, "messages": MESSAGES},
        headers={"Authorization": f"Bearer {key}"},
    )
    [record] = app.state.request_log.records
    found = (record.status_code, record.error_code, record.api_key_id, record.requested_model)
    assert found == expected


async def test_metrics_need_the_admin_token_and_count_each_request_once(http):
    async def ok_count():
        token = {"Authorization": "Bearer an-admin-token-for-tests"}
        text = (await http.get("/metrics", headers=token)).raise_for_status().text
        assert "switchboard_requests_in_progress 0.0" in text
        line = 'switchboard_requests_total{model="fake-ok",provider="fake",result="ok"} '
        return float(text.partition(line)[2].partition("\n")[0] or 0)

    assert (await http.get("/metrics")).status_code == 401
    before = await ok_count()
    chat = {"model": "fake-ok", "messages": MESSAGES}
    await http.post("/v1/chat/completions", json=chat)
    await http.post("/v1/chat/completions", json=chat | {"stream": True, "user": "someone else"})
    assert await ok_count() == before + 2


async def test_other_routes_are_not_logged(http):
    await http.get("/health")
    assert app.state.request_log.records == []


async def ask_with_limited_key(http):
    return await http.post(
        "/v1/chat/completions",
        json={"model": "fake-ok", "messages": MESSAGES},
        headers={"Authorization": "Bearer limited-key"},
    )


async def test_over_the_limit_is_refused_before_the_provider_is_asked(http, stub):
    replies = [await ask_with_limited_key(http) for _ in range(2)]
    assert [r.status_code for r in replies] == [200, 200]
    assert [r.headers["x-ratelimit-remaining-requests"] for r in replies] == ["1", "0"]

    stub.seen = None
    refused = await ask_with_limited_key(http)
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limit_exceeded"
    assert refused.headers["retry-after"] == "42"  # rounded up, so waiting that long is enough
    assert refused.headers["x-ratelimit-limit-requests"] == "2"
    assert stub.seen is None
    assert app.state.request_log.records[-1].error_code == "rate_limit_exceeded"


async def test_redis_down_stops_only_keys_with_a_limit(http, sdk, stub):
    app.state.rate_limiter.broken = True
    refused = await ask_with_limited_key(http)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "rate_limiter_unavailable"
    assert await sdk.chat.completions.create(model="fake-ok", messages=MESSAGES)


async def test_a_success_is_settled_with_its_real_tokens(sdk):
    await sdk.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert app.state.budgets.settled == [("the hold", 1, 2)]


@pytest.mark.parametrize(("may_have_cost", "tokens"), [(False, 0), (True, None)])
async def test_a_failure_is_settled_too(http, stub, may_have_cost, tokens):
    stub.result = ProviderError(ErrorKind.TIMEOUT, "slow", may_have_cost=may_have_cost)
    await http.post("/v1/chat/completions", json={"model": "fake-ok", "messages": MESSAGES})
    assert app.state.budgets.settled == [("the hold", tokens, tokens)]


async def test_an_empty_budget_stops_the_call_and_the_sdks_own_retries(http, stub):
    calls = 0

    async def count(request):
        nonlocal calls
        calls += 1

    http.event_hooks = {"request": [count]}
    app.state.budgets.refusal = GatewayError(429, "no", "insufficient_quota", "budget_exceeded")
    client = openai.AsyncOpenAI(
        base_url="http://gateway/v1", api_key="good-key", http_client=http, max_retries=2
    )
    with pytest.raises(openai.RateLimitError) as caught:
        await client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert caught.value.code == "budget_exceeded"
    assert (calls, stub.seen) == (1, None)


@pytest.mark.parametrize(
    "change",
    [{}, {"budget": 5}, {"budget_usd": -1}, {"budget_usd": "abc"}, {"requests_per_minute": 0}],
)
async def test_a_wrong_key_change_is_refused(http, change):
    response = await http.patch(
        "/admin/keys/1",
        json=change,
        headers={"Authorization": "Bearer an-admin-token-for-tests"},
    )
    assert response.status_code == 400


async def ask(http, headers=None, **fields):
    response = await http.post(
        "/v1/chat/completions",
        json={"model": "fake-ok", "messages": MESSAGES} | fields,
        headers=headers or {},
    )
    return response.headers["x-switchboard-cache"], response


async def test_a_repeated_question_does_not_reach_the_provider(http, stub):
    first, original = await ask(http)
    second, repeated = await ask(http, stream=False)
    assert (first, second, stub.calls) == ("miss", "hit", 1)
    assert repeated.json() == original.json()
    assert repeated.headers["x-switchboard-provider"] == "fake"
    assert len(app.state.budgets.settled) == 1  # the hit needs no budget
    assert [record.cache_hit for record in app.state.request_log.records] == [False, True]


async def test_an_empty_budget_can_still_use_saved_replies(http):
    await ask(http)
    app.state.budgets.refusal = GatewayError(429, "no", "insufficient_quota", "budget_exceeded")
    assert (await ask(http))[0] == "hit"


async def test_another_key_does_not_see_the_saved_reply(http, stub):
    await ask(http)
    state, _ = await ask(http, headers={"Authorization": "Bearer limited-key"})
    assert (state, stub.calls) == ("miss", 2)


async def test_no_cache_asks_again_and_saves_the_new_reply(http, stub, completion):
    await ask(http)
    stub.result = completion | {"id": "chatcmpl-newer"}
    state, response = await ask(http, headers={"Cache-Control": "no-cache"})
    assert (state, response.json()["id"]) == ("bypass", "chatcmpl-newer")
    state, response = await ask(http)
    assert (state, response.json()["id"]) == ("hit", "chatcmpl-newer")


async def test_no_store_saves_nothing(http):
    assert (await ask(http, headers={"Cache-Control": "no-store"}))[0] == "bypass"
    assert (await ask(http))[0] == "miss"


async def test_errors_are_not_saved(http, stub, completion):
    stub.result = ProviderError(ErrorKind.FAILED, "it broke")
    assert (await ask(http))[1].status_code == 502
    stub.result = completion
    state, response = await ask(http)
    assert (state, response.status_code) == ("miss", 200)


async def test_redis_down_only_means_no_cache(http, stub):
    app.state.cache._redis.broken = True
    for _ in range(2):
        state, response = await ask(http)
        assert (state, response.status_code) == ("miss", 200)
    assert stub.calls == 2


async def test_the_cache_can_be_turned_off(http, stub):
    app.state.cache = ResponseCache(StubRedis(), ttl_seconds=0)
    assert [(await ask(http))[0] for _ in range(2)] == ["bypass", "bypass"]
    assert stub.calls == 2


async def test_a_fallback_reply_is_marked_and_not_saved(http, stub):
    app.state.adapters["fake_down"] = down = StubAdapter()
    down.result = ProviderError(ErrorKind.UNREACHABLE, "refused")
    for _ in range(2):
        state, response = await ask(http, model="fake-with-backup")
        assert (state, response.status_code) == ("miss", 200)
        assert response.headers["x-switchboard-provider"] == "fake"
    record = app.state.request_log.records[0]
    assert (record.provider, record.fell_back, record.retry_count) == ("fake", True, 2)
    assert [a.error_code for a in record.attempts] == ["provider_unreachable"] * 3 + [None]


@pytest.mark.parametrize(
    ("kind", "retry_after", "calls"),
    [(ErrorKind.FAILED, None, 3), (ErrorKind.TIMEOUT, None, 1), (ErrorKind.RATE_LIMITED, 30, 1)],
)
async def test_the_sdk_does_not_multiply_our_retries(http, stub, kind, retry_after, calls):
    stub.result = ProviderError(kind, "it broke", retry_after=retry_after)
    _, response = await ask(http)
    assert stub.calls == calls
    if kind is ErrorKind.RATE_LIMITED:  # here waiting does help, so the client may do it
        assert response.headers["retry-after"] == "30"
        assert "x-should-retry" not in response.headers
    else:
        assert response.headers["x-should-retry"] == "false"


async def test_the_sdk_reads_a_stream(sdk, stub):
    stream = await sdk.chat.completions.create(model="fake-ok", messages=MESSAGES, stream=True)
    chunks = [chunk async for chunk in stream]
    assert "".join(chunk.choices[0].delta.content or "" for chunk in chunks) == "hello back"
    assert stream.response.headers["content-type"].startswith("text/event-stream")
    assert stream.response.headers["x-switchboard-provider"] == "fake"
    assert stream.response.headers["x-switchboard-cache"] == "miss"

    # The gateway needs the token counts, but this client did not ask to see them.
    assert stub.seen["stream_options"] == {"include_usage": True}
    assert all(chunk.usage is None for chunk in chunks)
    assert app.state.budgets.settled == [("the hold", 1, 2)]
    [record] = app.state.request_log.records
    assert (record.status_code, record.error_code) == (200, None)
    assert (record.prompt_tokens, record.completion_tokens) == (1, 2)
    assert 0 <= record.first_token_ms <= record.latency_ms


async def test_a_client_that_asks_for_token_counts_gets_them(sdk):
    stream = await sdk.chat.completions.create(
        model="fake-ok", messages=MESSAGES, stream=True, stream_options={"include_usage": True}
    )
    chunks = [chunk async for chunk in stream]
    assert (chunks[-1].choices, chunks[-1].usage.total_tokens) == ([], 3)


async def test_a_failure_before_the_first_word_has_a_normal_error_status(sdk, stub):
    stub.result = ProviderError(ErrorKind.FAILED, "it broke")
    with pytest.raises(openai.APIStatusError) as caught:
        await sdk.chat.completions.create(model="fake-ok", messages=MESSAGES, stream=True)
    assert (caught.value.status_code, caught.value.code) == (502, "provider_error")
    assert stub.calls == 3


async def test_a_failure_after_the_first_word_reaches_the_sdk(sdk, stub):
    stub.fails_midway = True
    stream = await sdk.chat.completions.create(
        model="fake-with-backup", messages=MESSAGES, stream=True
    )
    words = []
    with pytest.raises(openai.APIError, match="it broke midway"):
        async for chunk in stream:
            words.append(chunk.choices[0].delta.content)
    assert (words, stub.calls) == (["", "hello"], 1)
    [record] = app.state.request_log.records
    assert (record.status_code, record.error_code) == (200, "provider_error")
    assert app.state.budgets.settled[-1] == ("the hold", None, None)


async def ask_for_stream(http, **fields):
    state, response = await ask(http, stream=True, **fields)
    events = [event.removeprefix("data: ") for event in response.text.split("\n\n")[:-1]]
    return state, events


def text_in(events):
    chunks = [json.loads(event) for event in events if event != "[DONE]"]
    return "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"])


async def test_a_saved_stream_is_replayed_as_a_stream(http, stub):
    first, live = await ask_for_stream(http)
    second, replayed = await ask_for_stream(http)
    assert (first, second, stub.calls) == ("miss", "hit", 1)
    assert replayed == live  # chunk by chunk, so the client can't tell the difference
    assert len(app.state.budgets.settled) == 1
    record = app.state.request_log.records[1]
    assert (record.cache_hit, record.prompt_tokens, record.completion_tokens) == (True, 1, 2)
    assert (record.status_code, record.error_code) == (200, None)


async def test_the_sdk_reads_a_replayed_stream_with_token_counts(sdk, stub):
    for _ in range(2):
        stream = await sdk.chat.completions.create(
            model="fake-ok", messages=MESSAGES, stream=True, stream_options={"include_usage": True}
        )
        chunks = [chunk async for chunk in stream]
        assert "".join(c.choices[0].delta.content or "" for c in chunks[:-1]) == "hello back"
        assert (chunks[-1].choices, chunks[-1].usage.total_tokens) == ([], 3)
        assert all(chunk.usage is None for chunk in chunks[:-1])
    assert stub.calls == 1


@pytest.mark.parametrize("stream_first", [True, False])
async def test_streamed_and_whole_replies_share_the_cache(http, stub, stream_first):
    if stream_first:
        await ask_for_stream(http)
        state, response = await ask(http)
        reply = response.json()
        assert reply["object"] == "chat.completion"
        assert reply["choices"][0]["message"] == {"role": "assistant", "content": "hello back"}
        assert reply["choices"][0]["finish_reason"] == "stop"
        assert reply["usage"]["total_tokens"] == 3
    else:
        await ask(http)
        state, events = await ask_for_stream(http)
        assert (text_in(events), events[-1]) == ("hello back", "[DONE]")
    assert (state, stub.calls) == ("hit", 1)


async def test_a_broken_stream_is_not_saved(http, stub):
    stub.fails_midway = True
    assert (await ask_for_stream(http))[0] == "miss"
    stub.fails_midway = False
    state, events = await ask_for_stream(http)
    assert (state, events[-1], stub.calls) == ("miss", "[DONE]", 2)


async def test_streams_follow_the_other_cache_rules(http, stub):
    app.state.adapters["fake_down"] = down = StubAdapter()
    down.result = ProviderError(ErrorKind.UNREACHABLE, "refused")
    for _ in range(2):  # a fallback reply is not saved
        assert (await ask_for_stream(http, model="fake-with-backup"))[0] == "miss"
    no_store = {"Cache-Control": "no-store"}
    assert (await ask_for_stream(http, headers=no_store))[0] == "bypass"
    assert (await ask_for_stream(http))[0] == "miss"
    assert (await ask_for_stream(http, headers={"Cache-Control": "no-cache"}))[0] == "bypass"
    assert (await ask_for_stream(http))[0] == "hit"


async def test_redis_down_does_not_stop_a_stream(http):
    app.state.cache._redis.broken = True
    state, events = await ask_for_stream(http)
    assert (state, text_in(events), events[-1]) == ("miss", "hello back", "[DONE]")


async def test_a_paused_provider_gives_a_clear_error_and_a_status(http, stub):
    stub.result = ProviderError(ErrorKind.FAILED, "it broke")
    admin = {"Authorization": "Bearer an-admin-token-for-tests"}
    assert [(await ask(http))[1].status_code for _ in range(3)] == [502, 502, 503]
    assert stub.calls == 5

    _, response = await ask(http, stream=True)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "provider_paused")
    assert 1 <= int(response.headers["retry-after"]) <= 30
    assert "x-should-retry" not in response.headers  # waiting does help
    assert app.state.request_log.records[-1].error_code == "provider_paused"

    providers = {p["name"]: p for p in (await http.get("/admin/providers", headers=admin)).json()}
    paused = providers["fake"]
    assert (paused["status"], paused["failures_in_a_row"]) == ("paused", 5)
    assert 1 <= paused["paused_for_seconds"] <= 30
    assert providers["fake_down"]["status"] == "ok"
    assert (await http.get("/admin/providers")).status_code == 401


@pytest.fixture
async def live(http):
    """The gateway in live mode, with every call to a real provider answered by the test."""
    settings = app.state.settings.model_copy(
        update={
            "provider_mode": ProviderMode.LIVE,
            "groq_api_key": SecretStr("gsk-test"),
            "openrouter_api_key": SecretStr("sk-or-test"),
        }
    )
    answers = {}

    def handler(request):
        return answers[request.url.host](json.loads(request.content))

    catalog = catalog_for(settings)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        app.state.catalog = catalog
        app.state.adapters = {
            name: build_adapter(config, client, settings)
            for name, config in catalog.providers.items()
        }
        app.state.breakers = {name: Breaker(name, 5, 30) for name in catalog.providers}
        yield answers


@pytest.mark.parametrize("stream", [False, True])
async def test_openrouter_answers_when_groq_has_no_quota_left(http, live, completion, stream):
    def out_of_quota(body):
        assert body["model"] == "openai/gpt-oss-20b"
        error = {"message": "Rate limit reached for requests per day", "type": "requests"}
        return httpx.Response(429, json={"error": error}, headers={"retry-after": "3600"})

    def answer(body):
        assert body["model"] == "nvidia/nemotron-3.5-lightning:free"
        if not body.get("stream"):
            return httpx.Response(200, json=completion)
        events = [chunk({"content": "hello back"}), chunk({}, "stop")]
        text = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, text=f": OPENROUTER PROCESSING\n\n{text}data: [DONE]\n\n")

    live["api.groq.com"] = out_of_quota
    live["openrouter.ai"] = answer
    _, response = await ask(http, model="gpt-oss-20b", stream=stream)
    assert response.status_code == 200
    assert "hello back" in response.text
    assert response.headers["x-switchboard-provider"] == "openrouter"
    record = app.state.request_log.records[-1]
    assert (record.fell_back, record.retry_count) == (True, 0)
    assert [a.error_code for a in record.attempts] == ["provider_rate_limited", None]


def about(contact):
    return [{"role": "user", "content": f"Write to {contact}"}]


@pytest.fixture
def polite(stub, completion):
    """A provider whose reply repeats the placeholder, in pieces that cut it in two."""
    message = completion["choices"][0]["message"]
    message["content"] = "I wrote to [EMAIL_1]."

    async def stream(body):
        await stub.chat_completion(body)
        for text in ("I wrote", " to [EMA", "IL_1", "]."):
            yield chunk({"content": text})
        yield chunk({}, finish_reason="stop")

    stub.stream_chat_completion = stream
    return stub


@pytest.mark.parametrize("stream", [False, True])
async def test_private_data_stays_out_of_the_provider_and_the_cache(http, polite, stream):
    async def reply_to(contact):
        if stream:
            state, events = await ask_for_stream(http, messages=about(contact))
            return state, text_in(events)
        state, response = await ask(http, messages=about(contact))
        return state, response.json()["choices"][0]["message"]["content"]

    assert await reply_to("ravi@example.com") == ("miss", "I wrote to ravi@example.com.")
    assert polite.seen["messages"] == about("[EMAIL_1]")
    [saved] = app.state.cache._redis.saved.values()
    assert "I wrote to [EMAIL_1]." in saved
    assert "ravi" not in saved

    # The provider would get the same words again, so the saved reply fits this one too.
    assert await reply_to("meera@example.com") == ("hit", "I wrote to meera@example.com.")
    assert polite.calls == 1


async def test_a_fallback_does_not_see_private_data_either(http, polite):
    app.state.adapters["fake_down"] = down = StubAdapter()
    down.result = ProviderError(ErrorKind.UNREACHABLE, "refused")
    _, response = await ask(
        http, model="fake-with-backup", messages=about("ravi@example.com or 98765 43210")
    )
    assert down.seen["messages"] == polite.seen["messages"] == about("[EMAIL_1] or [PHONE_1]")
    assert response.json()["choices"][0]["message"]["content"] == "I wrote to ravi@example.com."
    assert response.headers["x-switchboard-hidden"] == "2"


async def test_hiding_can_be_turned_off(http, stub, monkeypatch):
    monkeypatch.setattr(app.state.settings, "hide_private_data", False)
    _, response = await ask(http, messages=about("ravi@example.com"))
    assert stub.seen["messages"] == about("ravi@example.com")
    assert "x-switchboard-hidden" not in response.headers
