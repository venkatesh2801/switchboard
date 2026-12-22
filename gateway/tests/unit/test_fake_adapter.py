"""The adapter's contract: a reply, or a ProviderError of the right kind."""

import json

import httpx
import pytest

from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter

BODY = {"model": "fake-ok", "messages": [{"role": "user", "content": "hello"}], "temperature": 0}


async def call(handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await FakeAdapter(client, "http://fake/v1", total_timeout=5).chat_completion(BODY)


def raises(error):
    def handler(request):
        raise error

    return handler


def replies(status, **kwargs):
    return lambda request: httpx.Response(status, **kwargs)


async def test_sends_the_request_and_returns_the_reply(completion):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=completion)

    assert await call(handler) == completion
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "http://fake/v1/chat/completions"
    assert json.loads(seen[0].content) == BODY


@pytest.mark.parametrize(
    ("handler", "kind"),
    [
        pytest.param(replies(400, json={}), ErrorKind.INVALID_REQUEST, id="400"),
        pytest.param(replies(401, json={}), ErrorKind.AUTH_FAILED, id="401"),
        pytest.param(replies(404, json={}), ErrorKind.MODEL_MISSING, id="404"),
        pytest.param(replies(429, json={}), ErrorKind.RATE_LIMITED, id="429"),
        pytest.param(replies(500, text="oops"), ErrorKind.FAILED, id="500"),
        pytest.param(replies(200, text="<html>"), ErrorKind.FAILED, id="not-json"),
        pytest.param(replies(200, json={}), ErrorKind.FAILED, id="no-choices"),
        pytest.param(replies(200, json=["a"]), ErrorKind.FAILED, id="not-an-object"),
        pytest.param(raises(httpx.ReadTimeout("slow")), ErrorKind.TIMEOUT, id="read-timeout"),
        pytest.param(raises(httpx.ConnectTimeout("slow")), ErrorKind.TIMEOUT, id="connect-timeout"),
        pytest.param(raises(httpx.PoolTimeout("full")), ErrorKind.OVERLOADED, id="pool-full"),
        pytest.param(raises(httpx.ConnectError("refused")), ErrorKind.UNREACHABLE, id="refused"),
        pytest.param(raises(httpx.RemoteProtocolError("cut")), ErrorKind.FAILED, id="dropped"),
    ],
)
async def test_failures_become_provider_errors(handler, kind):
    with pytest.raises(ProviderError) as caught:
        await call(handler)
    assert caught.value.kind == kind


@pytest.mark.parametrize(
    ("handler", "may_have_cost"),
    [
        pytest.param(replies(400, json={}), False, id="refused"),
        pytest.param(replies(500, text="oops"), False, id="server-error"),
        pytest.param(raises(httpx.PoolTimeout("full")), False, id="never-sent"),
        pytest.param(raises(httpx.ConnectTimeout("slow")), False, id="never-connected"),
        pytest.param(raises(httpx.ConnectError("refused")), False, id="connection-refused"),
        pytest.param(raises(httpx.ReadTimeout("slow")), True, id="no-reply-in-time"),
        pytest.param(raises(httpx.RemoteProtocolError("cut")), True, id="dropped"),
        pytest.param(replies(200, text="<html>"), True, id="unreadable-success"),
    ],
)
async def test_says_if_a_failed_call_may_have_cost_money(handler, may_have_cost):
    with pytest.raises(ProviderError) as caught:
        await call(handler)
    assert caught.value.may_have_cost is may_have_cost


@pytest.mark.parametrize(
    ("header", "expected"),
    [("1", 1), ("0.5", 0.5), (None, None), ("Wed, 21 Oct 2026 07:28:00 GMT", None)]
    + [("-1", None), ("nan", None), ("inf", None)],
)
async def test_reads_how_long_the_provider_wants_us_to_wait(header, expected):
    headers = {"retry-after": header} if header else {}
    with pytest.raises(ProviderError) as caught:
        await call(replies(429, json={}, headers=headers))
    assert caught.value.retry_after == expected


async def test_keeps_the_providers_message_and_code():
    error = {"message": "bad logprobs", "code": "unsupported"}
    with pytest.raises(ProviderError) as caught:
        await call(replies(400, json={"error": error}))
    assert (caught.value.message, caught.value.code) == ("bad logprobs", "unsupported")
