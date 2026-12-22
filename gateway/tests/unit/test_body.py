"""Large requests: strangers can't make the gateway read them, and clients have a limit."""

from importlib import import_module
from pkgutil import iter_modules
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from pydantic import BaseModel, SecretStr
from starlette.requests import Request

from app import routes
from app.body import JsonBody
from app.errors import GatewayError
from app.main import app


class Note(BaseModel):
    text: str


def request_of(*pieces, then=None):
    """A request whose body arrives in these pieces, and what is left of them."""
    waiting = [{"type": "http.request", "body": piece, "more_body": True} for piece in pieces]
    waiting.append(then or {"type": "http.request", "body": b"", "more_body": False})

    async def receive():
        return waiting.pop(0)

    return Request({"type": "http", "method": "POST", "headers": []}, receive), waiting


async def test_a_body_in_pieces_is_joined():
    request, _ = request_of(b'{"text": ', b'"hi"}')
    assert await JsonBody(Note, 14)(request) == Note(text="hi")  # exactly the limit


async def test_reading_stops_at_the_limit():
    request, waiting = request_of(b'{"text": ', b'"hi"} ', b"never read")
    with pytest.raises(GatewayError) as caught:
        await JsonBody(Note, 14)(request)
    assert (caught.value.status, caught.value.body["code"]) == (413, "request_too_large")
    assert len(waiting) == 2


async def test_a_client_that_leaves_halfway_is_not_our_bug():
    request, _ = request_of(b'{"text": ', then={"type": "http.disconnect"})
    with pytest.raises(GatewayError) as caught:
        await JsonBody(Note, 14)(request)
    assert caught.value.status == 400


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/v1/chat/completions"), ("POST", "/admin/keys"), ("PATCH", "/admin/keys/1")],
)
async def test_the_body_of_a_stranger_is_not_read(monkeypatch, method, path):
    settings = Mock(admin_token=SecretStr("the-real-admin-token"))
    monkeypatch.setattr(app.state, "settings", settings, raising=False)
    monkeypatch.setattr(app.state, "keys", Mock(verify=AsyncMock(return_value=None)), raising=False)
    monkeypatch.setattr(app.state, "request_log", Mock(), raising=False)
    read = 0

    async def body():
        nonlocal read
        while read < 100:
            read += 1
            yield b"x" * 1000

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
        headers = {"authorization": "Bearer made-up"}
        response = await client.request(method, path, content=body(), headers=headers)
    assert (response.status_code, read) == (401, 0)


def test_no_route_lets_fastapi_read_the_body():
    # It would do so before the key is checked, and without a limit.
    modules = [import_module(f"app.routes.{m.name}") for m in iter_modules(routes.__path__)]
    found = [r for module in modules if hasattr(module, "router") for r in module.router.routes]
    assert len(found) > 10
    assert [route.path for route in found if getattr(route, "body_field", None)] == []
