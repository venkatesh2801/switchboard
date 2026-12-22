"""These run against a real server on a real port. An in-process test client
would skip the network, and the network is where three of the failures live."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import openai
import pytest

ROOT = Path(__file__).parent.parent
FIRST_TOKEN_DELAY = 1.0
REPLY = "This is a fixed ten word reply from the fake."


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def url():
    port = free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT,
        env={**os.environ, "FAKE_HANG_SECONDS": "3",
             "FAKE_SLOW_SECONDS": str(FIRST_TOKEN_DELAY)},
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                httpx.get(f"{base}/health")
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        else:
            pytest.fail("fake provider did not start")
        yield base
    finally:
        server.terminate()
        server.wait()


@pytest.fixture
async def client(url):
    async with httpx.AsyncClient(base_url=url, timeout=10) as c:
        yield c


@pytest.fixture
async def sdk(url):
    async with openai.AsyncOpenAI(base_url=f"{url}/v1", api_key="unused", max_retries=0) as c:
        yield c


def body(model="fake-ok", **extra):
    return {"model": model, "messages": [{"role": "user", "content": "one two three"}]} | extra


async def test_openai_sdk_can_read_a_reply(sdk):
    r = await sdk.chat.completions.create(**body())
    assert r.choices[0].message.content == REPLY
    assert (r.usage.prompt_tokens, r.usage.completion_tokens, r.usage.total_tokens) == (3, 10, 13)


async def test_openai_sdk_can_read_a_stream(sdk):
    stream = await sdk.chat.completions.create(
        **body(stream=True, stream_options={"include_usage": True}))
    chunks = [c async for c in stream]
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text == REPLY
    assert chunks[-2].choices[0].finish_reason == "stop"
    assert chunks[-1].choices == [] and chunks[-1].usage.total_tokens == 13


async def test_stream_ends_with_done(client):
    r = await client.post("/v1/chat/completions", json=body(stream=True))
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.text.endswith("data: [DONE]\n\n")


@pytest.mark.parametrize("stream", [False, True])
async def test_echo_repeats_the_last_message(client, stream):
    messages = [{"role": "system", "content": "x"}, {"role": "user", "content": "Call 98765 43210"}]
    r = await client.post("/v1/chat/completions", json=body(
        "fake-echo", messages=messages, stream=stream))
    if stream:
        chunks = [json.loads(line[6:]) for line in r.text.split("\n\n") if "{" in line]
        pieces = [c["choices"][0]["delta"].get("content", "") for c in chunks]
        assert pieces == ["", "Call", " 987", "65 4", "3210", ""]
    else:
        assert r.json()["choices"][0]["message"]["content"] == "Call 98765 43210"


async def test_rate_limit(client, sdk):
    r = await client.post("/v1/chat/completions", json=body("fake-429"))
    assert r.status_code == 429
    assert r.headers["retry-after"] == "1"
    assert r.json()["error"]["code"] == "rate_limit_exceeded"
    with pytest.raises(openai.RateLimitError):
        await sdk.chat.completions.create(**body("fake-429"))


async def test_server_error(sdk):
    with pytest.raises(openai.InternalServerError):
        await sdk.chat.completions.create(**body("fake-500"))


async def test_not_json_still_says_200(client):
    r = await client.post("/v1/chat/completions", json=body("fake-not-json"))
    assert r.status_code == 200
    with pytest.raises(ValueError):
        r.json()


@pytest.mark.parametrize("field", ["max_tokens", "max_completion_tokens"])
async def test_output_limit_cuts_the_reply(client, field):
    r = (await client.post("/v1/chat/completions", json=body(**{field: 4}))).json()
    assert r["choices"][0]["message"]["content"] == "This is a fixed"
    assert r["choices"][0]["finish_reason"] == "length"
    assert r["usage"]["completion_tokens"] == 4


async def test_prompt_words_are_counted_in_text_parts(client):
    parts = [{"type": "text", "text": "one two"}, {"type": "text", "text": "three"}]
    r = await client.post("/v1/chat/completions", json={
        "model": "fake-ok", "messages": [{"role": "user", "content": parts}]})
    assert r.json()["usage"]["prompt_tokens"] == 3


async def test_timeout_is_a_read_timeout(client):
    with pytest.raises(httpx.ReadTimeout):
        await client.post("/v1/chat/completions", json=body("fake-timeout"), timeout=0.5)


async def test_a_stuck_request_does_not_block_others(client):
    stuck = asyncio.create_task(client.post("/v1/chat/completions", json=body("fake-timeout")))
    await asyncio.sleep(0.3)
    start = time.perf_counter()
    r = await client.post("/v1/chat/completions", json=body())
    elapsed = time.perf_counter() - start
    assert not stuck.done()
    assert r.status_code == 200 and elapsed < 1
    await stuck


async def test_flaky_fails_twice_per_question_and_then_works(client):
    async def ask(words):
        messages = [{"role": "user", "content": words}]
        r = await client.post("/v1/chat/completions", json=body("fake-flaky", messages=messages))
        return r.status_code

    assert [await ask("a") for _ in range(2)] == [500, 500]
    assert await ask("b") == 500  # another question has its own count
    assert [await ask("a") for _ in range(2)] == [200, 500]


async def test_connection_refused():
    async with httpx.AsyncClient() as c:
        with pytest.raises(httpx.ConnectError):
            await c.post(f"http://127.0.0.1:{free_port()}/v1/chat/completions", json=body())


async def test_slow_first_token_sends_headers_first(client):
    start = time.perf_counter()
    async with client.stream("POST", "/v1/chat/completions",
                             json=body("fake-slow-first-token", stream=True)) as r:
        headers_at = time.perf_counter() - start
        await anext(r.aiter_lines())
        first_token_at = time.perf_counter() - start
    assert r.status_code == 200
    assert headers_at < FIRST_TOKEN_DELAY / 2
    assert first_token_at >= FIRST_TOKEN_DELAY


@pytest.mark.parametrize("bad, status", [
    ({"model": "fake-ok"}, 400),
    ({"model": "fake-ok", "messages": []}, 400),
    ({"model": "gpt-nope", "messages": [{"role": "user", "content": "hi"}]}, 404),
])
async def test_bad_requests_use_openai_error_shape(client, bad, status):
    r = await client.post("/v1/chat/completions", json=bad)
    assert r.status_code == status
    assert set(r.json()["error"]) == {"message", "type", "param", "code"}


async def test_midstream_error_comes_after_three_words(sdk):
    words = []
    with pytest.raises(openai.APIError):
        async for chunk in await sdk.chat.completions.create(**body("fake-midstream-error", stream=True)):
            words.append(chunk.choices[0].delta.content)
    assert words == ["", "This", " is", " a"]


async def test_midstream_cut_drops_the_connection_after_three_words(client):
    received = ""
    with pytest.raises(httpx.RemoteProtocolError):
        async with client.stream("POST", "/v1/chat/completions",
                                 json=body("fake-midstream-cut", stream=True)) as r:
            assert r.status_code == 200
            async for text in r.aiter_text():
                received += text
    assert received.count("data: ") == 4
    assert "[DONE]" not in received


@pytest.mark.parametrize("model", ["fake-midstream-error", "fake-midstream-cut"])
async def test_midstream_failures_without_a_stream_are_plain_errors(client, model):
    assert (await client.post("/v1/chat/completions", json=body(model))).status_code == 500
