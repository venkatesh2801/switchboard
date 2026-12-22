"""Run against the live stack: docker compose up --build --wait, then pytest -m e2e."""

import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import openai
import pytest

pytestmark = pytest.mark.e2e
GATEWAY = os.environ.get("SWITCHBOARD_URL", "http://localhost:8000")
MESSAGES = [{"role": "user", "content": "hello"}]


def admin_token():
    if token := os.environ.get("ADMIN_TOKEN"):
        return token
    env_file = Path(__file__).parents[3] / ".env"
    return re.search(r"^ADMIN_TOKEN=(.+)$", env_file.read_text(), re.MULTILINE)[1].strip()


@pytest.fixture(scope="module")
def admin():
    headers = {"Authorization": f"Bearer {admin_token()}"}
    with httpx.Client(base_url=GATEWAY, headers=headers) as client:
        assert client.get("/health").json()["provider_mode"] == "fake"
        yield client


@pytest.fixture(scope="module")
def key(admin):
    created = admin.post("/admin/keys", json={"name": "e2e tests"}).raise_for_status().json()
    yield created["key"]
    admin.delete(f"/admin/keys/{created['id']}").raise_for_status()


def sdk(key):
    return openai.OpenAI(base_url=f"{GATEWAY}/v1", api_key=key, max_retries=0)


@pytest.fixture
def client(key):
    return sdk(key)


def test_a_revoked_key_stops_working(admin):
    created = admin.post("/admin/keys", json={"name": "e2e revoked"}).json()
    client = sdk(created["key"])
    client.models.list()
    assert created["key"] not in admin.get("/admin/keys").text
    assert admin.delete(f"/admin/keys/{created['id']}").status_code == 204
    with pytest.raises(openai.AuthenticationError) as caught:
        client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert caught.value.code == "invalid_api_key"


def test_a_burst_gets_exactly_its_limit(admin):
    created = admin.post("/admin/keys", json={"name": "e2e limited"}).json()
    path = f"/admin/keys/{created['id']}"
    assert admin.patch(path, json={"requests_per_minute": 5}).json()["requests_per_minute"] == 5

    def ask(_):
        try:
            sdk(created["key"]).chat.completions.create(model="fake-ok", messages=MESSAGES)
        except openai.RateLimitError as error:
            assert 1 <= int(error.response.headers["retry-after"]) <= 60
            return error.code
        return "ok"

    with ThreadPoolExecutor(20) as pool:
        results = Counter(pool.map(ask, range(20)))
    admin.delete(path)
    assert results == {"ok": 5, "rate_limit_exceeded": 15}


def test_openai_sdk_with_only_base_url_and_key_changed(client):
    reply = client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert reply.object == "chat.completion"
    assert reply.choices[0].message.role == "assistant"
    assert reply.choices[0].message.content


def test_a_slow_reply_still_arrives(client):
    reply = client.chat.completions.create(model="fake-slow-first-token", messages=MESSAGES)
    assert reply.choices[0].message.content


@pytest.mark.parametrize(
    ("model", "status", "code"),
    [
        ("fake-429", 429, "provider_rate_limited"),
        ("fake-500", 502, "provider_error"),
        ("fake-not-json", 502, "provider_error"),
        ("fake-timeout", 504, "provider_timeout"),
        ("fake-refused", 502, "provider_unreachable"),
        ("no-such-model", 404, "model_not_found"),
    ],
)
def test_each_failure_arrives_as_the_spec_says(client, model, status, code):
    with pytest.raises(openai.APIStatusError) as caught:
        client.chat.completions.create(model=model, messages=MESSAGES)
    assert (caught.value.status_code, caught.value.code) == (status, code)
    # A model missing from the fake also gives provider_error, so rule that out.
    assert "does not exist" not in caught.value.message
