"""What OpenRouter does differently. Nothing here contacts OpenRouter or Groq."""

import json

import httpx
import pytest

from app.catalog import ProviderConfig
from app.main import build_adapter
from app.providers.base import ErrorKind, ProviderError
from app.providers.openrouter import OpenRouterAdapter
from app.settings import Settings

URL = "https://openrouter.test/api/v1"


def answer(status, content):
    if isinstance(content, dict):
        content = json.dumps(content)
    return httpx.MockTransport(lambda request: httpx.Response(status, text=content))


async def call(status, content):
    async with httpx.AsyncClient(transport=answer(status, content)) as client:
        return await OpenRouterAdapter(client, URL, 5, "sk-or-test").chat_completion({})


async def stream(content):
    chunks = []
    async with httpx.AsyncClient(transport=answer(200, content)) as client:
        async for chunk in OpenRouterAdapter(client, URL, 5, "sk").stream_chat_completion({}):
            chunks.append(chunk)
    return chunks


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, ErrorKind.INVALID_REQUEST),
        (401, ErrorKind.AUTH_FAILED),
        (402, ErrorKind.AUTH_FAILED),
        (404, ErrorKind.MODEL_MISSING),
        (408, ErrorKind.TIMEOUT),
        (429, ErrorKind.RATE_LIMITED),
        (502, ErrorKind.FAILED),
        (503, ErrorKind.FAILED),
    ],
)
@pytest.mark.parametrize("in_the_body", [False, True], ids=["as-status", "status-200"])
async def test_status_codes_count_in_the_body_too(status, kind, in_the_body):
    body = {"error": {"code": status, "message": "no", "metadata": {}}}
    with pytest.raises(ProviderError) as caught:
        await call(200 if in_the_body else status, body)
    assert (caught.value.kind, caught.value.message) == (kind, "no")


@pytest.mark.parametrize("error", [{"error": {"code": 502, "message": "died"}}, {}])
async def test_a_reply_that_broke_off_is_an_error(error):
    choice = {"message": {"content": "half a"}, "finish_reason": "error"} | error
    with pytest.raises(ProviderError) as caught:
        await call(200, {"choices": [choice]})
    assert caught.value.kind is ErrorKind.FAILED
    assert caught.value.may_have_cost


async def test_a_stream_with_its_comments_and_its_usage_chunk():
    usage = {"prompt_tokens": 1, "completion_tokens": 2}
    end = {"index": 0, "delta": {"content": ""}, "finish_reason": "stop"}
    events = [
        ": OPENROUTER PROCESSING",
        'data: {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}]}',
        ": OPENROUTER PROCESSING",
        f"data: {json.dumps({'choices': [end], 'usage': usage})}",
        "data: [DONE]",
    ]
    chunks = await stream("\n\n".join(events) + "\n\n")
    assert len(chunks) == 2
    assert chunks[-1]["usage"] == usage


async def test_an_error_in_the_middle_of_a_stream():
    choice = {"index": 0, "delta": {"content": ""}, "finish_reason": "error"}
    chunk = {"error": {"code": "server_error", "message": "disconnected"}, "choices": [choice]}
    with pytest.raises(ProviderError, match="disconnected") as caught:
        await stream(f"data: {json.dumps(chunk)}\n\n")
    assert caught.value.kind is ErrorKind.FAILED


async def test_sends_our_key_to_the_right_address(completion):
    def handler(request):
        assert request.headers["authorization"] == "Bearer sk-or-test"
        assert str(request.url) == f"{URL}/chat/completions"
        return httpx.Response(200, json=completion)

    settings = Settings(
        database_url="unused",
        redis_url="unused",
        admin_token="an-admin-token-for-tests",
        openrouter_api_key="sk-or-test\n",  # pasted with a line ending
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        config = ProviderConfig(kind="openrouter", base_url=URL)
        assert await build_adapter(config, client, settings).chat_completion({}) == completion
