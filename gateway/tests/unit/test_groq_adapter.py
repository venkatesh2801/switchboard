"""Only what differs from the fake adapter. Nothing here contacts Groq."""

import httpx
import pytest

from app.catalog import ProviderConfig
from app.main import build_adapter
from app.providers.base import ErrorKind, ProviderError
from app.providers.groq import GroqAdapter
from app.settings import Settings

URL = "https://groq.test/openai/v1"


async def call(handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = GroqAdapter(client, URL, total_timeout=5, api_key="gsk-test")
        return await adapter.chat_completion({"model": "m", "messages": []})


async def test_sends_our_key_to_the_right_address(completion):
    def handler(request):
        assert request.headers["authorization"] == "Bearer gsk-test"
        assert str(request.url) == f"{URL}/chat/completions"
        return httpx.Response(200, json=completion)

    assert await call(handler) == completion


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, ErrorKind.INVALID_REQUEST),
        (401, ErrorKind.AUTH_FAILED),
        (413, ErrorKind.INVALID_REQUEST),
        (429, ErrorKind.RATE_LIMITED),
        (498, ErrorKind.RATE_LIMITED),
        (503, ErrorKind.FAILED),
    ],
)
async def test_groqs_status_codes(status, kind):
    # Groq's errors have a message and a type, but often no code.
    body = {"error": {"message": "no", "type": "some_error"}}
    with pytest.raises(ProviderError) as caught:
        await call(lambda request: httpx.Response(status, json=body))
    assert (caught.value.kind, caught.value.message) == (kind, "no")


@pytest.mark.parametrize("kind", ["groq", "openrouter"])
def test_live_mode_without_a_key_stops_startup(kind):
    settings = Settings(
        database_url="unused",
        redis_url="unused",
        admin_token="an-admin-token-for-tests",
        provider_mode="live",
        **{"groq_api_key": "gsk-test", "openrouter_api_key": "sk-test"} | {f"{kind}_api_key": " "},
    )
    with pytest.raises(ValueError, match=f"{kind.upper()}_API_KEY is empty"):
        build_adapter(ProviderConfig(kind=kind, base_url=URL), None, settings)


async def test_groqs_own_field_for_a_stream_that_stopped_early():
    text = (
        'data: {"choices": [], "x_groq": {"id": "req_1", "error": "ran out"}}\n\ndata: [DONE]\n\n'
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=text))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ProviderError, match="ran out"):
            async for _ in GroqAdapter(client, URL, 5, "key").stream_chat_completion({}):
                pass
