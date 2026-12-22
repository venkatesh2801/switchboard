"""The gateway's HTTP surface, driven by the real OpenAI SDK with a stub adapter."""

import httpx2  # the OpenAI SDK's client library, a separate package from httpx
import openai
import pytest

from app.main import app
from app.providers.base import ErrorKind, ProviderError

MESSAGES = [{"role": "user", "content": "hello"}]


class StubAdapter:
    def __init__(self):
        self.result = None
        self.seen = None

    async def chat_completion(self, body):
        self.seen = body
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
async def stub(completion):
    async with app.router.lifespan_context(app):
        adapter = StubAdapter()
        adapter.result = completion
        app.state.adapters["fake"] = adapter
        yield adapter


@pytest.fixture
async def http(stub):
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(transport=transport, base_url="http://gateway") as client:
        yield client


@pytest.fixture
def sdk(http):
    # The SDK retries 429 and 5xx twice by default, which would hide failures here.
    return openai.AsyncOpenAI(
        base_url="http://gateway/v1", api_key="unused", http_client=http, max_retries=0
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


async def test_streaming_is_refused(sdk, stub):
    with pytest.raises(openai.BadRequestError) as caught:
        await sdk.chat.completions.create(model="fake-ok", messages=MESSAGES, stream=True)
    assert (caught.value.param, caught.value.code) == ("stream", "streaming_not_supported")
    assert stub.seen is None


@pytest.mark.parametrize(
    ("kwargs", "param"),
    [
        ({"json": {"messages": MESSAGES}}, "model"),
        ({"json": {"model": "fake-ok", "messages": []}}, "messages"),
        ({"content": "{oops", "headers": {"content-type": "application/json"}}, None),
    ],
    ids=["no-model", "no-messages", "not-json"],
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
