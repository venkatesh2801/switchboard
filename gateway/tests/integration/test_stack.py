"""Run against the live stack: docker compose up --build --wait, then pytest -m e2e."""

import os

import openai
import pytest

pytestmark = pytest.mark.e2e
MESSAGES = [{"role": "user", "content": "hello"}]


@pytest.fixture
def client():
    return openai.OpenAI(
        base_url=os.environ.get("SWITCHBOARD_URL", "http://localhost:8000/v1"),
        api_key="unused-until-layer-2",
        max_retries=0,
    )


def test_openai_sdk_with_only_base_url_changed(client):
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
