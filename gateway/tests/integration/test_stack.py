"""Run against the live stack: docker compose up --build --wait, then pytest -m e2e."""

import os
import re
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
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
    """A client that skips the cache, because these tests send the same words many times."""
    return openai.OpenAI(
        base_url=f"{GATEWAY}/v1",
        api_key=key,
        max_retries=0,
        default_headers={"Cache-Control": "no-cache"},
    )


def wait_for_pause(admin, name):
    [provider] = [p for p in admin.get("/admin/providers").json() if p["name"] == name]
    time.sleep(provider["paused_for_seconds"])


@pytest.fixture(autouse=True)
def the_fake_provider_is_healthy(admin, key):
    """Failures in earlier tests must not add up to a pause. One success clears the count."""
    wait_for_pause(admin, "fake")
    sdk(key).chat.completions.create(model="fake-ok", messages=MESSAGES)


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


def test_a_burst_never_passes_the_budget(admin):
    created = admin.post("/admin/keys", json={"name": "e2e budget"}).json()
    path = f"/admin/keys/{created['id']}"
    assert admin.patch(path, json={"budget_usd": 0.001}).json()["budget_usd"] == "0.001000"

    def ask(_):
        try:
            sdk(created["key"]).chat.completions.create(model="fake-ok", messages=MESSAGES)
        except openai.RateLimitError as error:
            return error.code
        return "ok"

    with ThreadPoolExecutor(20) as pool:
        results = Counter(pool.map(ask, range(100)))
    [row] = [row for row in admin.get("/admin/keys").json() if row["id"] == created["id"]]
    admin.delete(path)
    assert results["budget_exceeded"] > 0
    assert results["ok"] + results["budget_exceeded"] == 100
    # Each call costs 1 x $1 + 10 x $2 per million tokens.
    assert Decimal(row["spent_usd"]) == results["ok"] * Decimal("0.000021")
    assert Decimal(row["spent_usd"]) <= Decimal("0.001")
    assert row["held_usd"] == "0.00000000"


def test_a_repeated_question_is_answered_from_the_cache_for_free(admin):
    created = admin.post("/admin/keys", json={"name": "e2e cache"}).json()
    path = f"/admin/keys/{created['id']}"
    admin.patch(path, json={"budget_usd": 1})
    client = openai.OpenAI(base_url=f"{GATEWAY}/v1", api_key=created["key"], max_retries=0)

    def ask(model="fake-slow-first-token"):
        raw = client.chat.completions.with_raw_response.create(model=model, messages=MESSAGES)
        return raw.headers["x-switchboard-cache"], raw.parse().id, raw.elapsed.total_seconds()

    first, first_id, slow = ask()
    second, second_id, fast = ask()
    assert (first, second) == ("miss", "hit")
    assert first_id == second_id
    assert slow >= 3
    assert fast < 1
    assert ask(model="fake-ok")[0] == "miss"  # a different model is a different question
    [row] = [row for row in admin.get("/admin/keys").json() if row["id"] == created["id"]]
    admin.delete(path)
    assert row["spent_usd"] == "0.00004200"  # two paid replies, not three


def test_a_short_failure_is_hidden_by_retries(client):
    words = [{"role": "user", "content": f"flaky {uuid.uuid4()}"}]
    raw = client.chat.completions.with_raw_response.create(model="fake-flaky", messages=words)
    assert raw.parse().choices[0].message.content


def test_a_provider_that_is_down_is_replaced(client):
    raw = client.chat.completions.with_raw_response.create(
        model="fake-with-backup", messages=MESSAGES
    )
    assert raw.parse().choices[0].message.content
    assert raw.headers["x-switchboard-provider"] == "fake"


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
def test_each_failure_arrives_as_the_spec_says(admin, client, model, status, code):
    if model == "fake-refused":
        wait_for_pause(admin, "fake_down")
    with pytest.raises(openai.APIStatusError) as caught:
        client.chat.completions.create(model=model, messages=MESSAGES)
    assert (caught.value.status_code, caught.value.code) == (status, code)
    # A model missing from the fake also gives provider_error, so rule that out.
    assert "does not exist" not in caught.value.message


def stream(client, model, **options):
    return client.chat.completions.create(model=model, messages=MESSAGES, stream=True, **options)


def words_of(reply):
    """Collects the words, with the time each one arrived."""
    for chunk in reply:
        if chunk.choices and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content, time.perf_counter()


def test_a_stream_arrives_word_by_word(client):
    words, times = zip(*words_of(stream(client, "fake-ok")), strict=True)
    assert "".join(words) == "This is a fixed ten word reply from the fake."
    assert times[-1] - times[0] > 0.3  # the fake waits 0.05 s after each of the ten words


def test_a_stream_switches_provider_before_the_first_word(client):
    reply = stream(client, "fake-with-backup")
    assert reply.response.headers["x-switchboard-provider"] == "fake"
    assert len(list(words_of(reply))) == 10


@pytest.mark.parametrize("model", ["fake-midstream-error", "fake-midstream-cut"])
def test_a_stream_that_breaks_halfway_is_reported(client, model):
    words = []
    with pytest.raises(openai.APIError) as caught:
        for word, _ in words_of(stream(client, model)):
            words.append(word)
    assert "".join(words) == "This is a"
    assert caught.value.code == "provider_error"


def test_a_stream_that_never_starts_gets_an_error_status(client):
    with pytest.raises(openai.InternalServerError) as caught:
        stream(client, "fake-500")
    assert caught.value.status_code == 502


def test_streams_are_paid_from_the_budget(admin):
    created = admin.post("/admin/keys", json={"name": "e2e stream budget"}).json()
    path = f"/admin/keys/{created['id']}"
    admin.patch(path, json={"budget_usd": 1})
    client = sdk(created["key"])

    def spent():
        [row] = [row for row in admin.get("/admin/keys").json() if row["id"] == created["id"]]
        return Decimal(row["spent_usd"]), Decimal(row["held_usd"])

    list(stream(client, "fake-ok"))
    finished = Decimal("0.000021")  # 1 word in, 10 words out
    assert wait_until_nothing_is_held(spent) == finished

    # Leaving early costs the whole hold, which is more than the real price.
    reply = stream(client, "fake-ok")
    next(words_of(reply))
    reply.close()
    assert wait_until_nothing_is_held(spent) > 2 * finished
    admin.delete(path)


def wait_until_nothing_is_held(spent):
    """The client can see the end of a stream just before the gateway has settled it."""
    for _ in range(50):
        total, held = spent()
        if held == 0:
            return total
        time.sleep(0.05)
    pytest.fail("the hold was never settled")


def test_a_repeated_stream_comes_from_the_cache(admin):
    created = admin.post("/admin/keys", json={"name": "e2e stream cache"}).json()
    client = openai.OpenAI(base_url=f"{GATEWAY}/v1", api_key=created["key"], max_retries=0)

    def ask(model="fake-ok"):
        started = time.perf_counter()
        reply = stream(client, model, stream_options={"include_usage": True})
        chunks = [chunk.to_dict() for chunk in reply]
        state = reply.response.headers["x-switchboard-cache"]
        return state, chunks, time.perf_counter() - started

    first, live, slow = ask()
    second, replayed, fast = ask()
    assert (first, second) == ("miss", "hit")
    assert replayed == live
    assert slow > 0.4
    assert fast < 0.3

    whole = client.chat.completions.with_raw_response.create(model="fake-ok", messages=MESSAGES)
    assert whole.headers["x-switchboard-cache"] == "hit"
    assert whole.parse().choices[0].message.content == (
        "This is a fixed ten word reply from the fake."
    )

    for _ in range(2):  # a stream that broke is never saved
        with pytest.raises(openai.APIError):
            ask("fake-midstream-cut")
    admin.delete(f"/admin/keys/{created['id']}")


def provider_status(admin, name):
    [provider] = [p for p in admin.get("/admin/providers").json() if p["name"] == name]
    return provider["status"]


@pytest.mark.parametrize("stream", [False, True])
def test_private_data_is_hidden_from_the_provider(client, stream):
    text = "Ravi: ravi@example.com, +91 98765 43210, 2345 6789 0124, ABCPE1234F."
    raw = client.chat.completions.with_raw_response.create(
        model="fake-echo",
        messages=[{"role": "user", "content": text}],
        stream=stream,
        stream_options={"include_usage": True} if stream else openai.omit,
    )
    if stream:
        *chunks, last = raw.parse()  # each has 4 characters, so all placeholders are cut
        assert "".join(chunk.choices[0].delta.content or "" for chunk in chunks) == text
    else:
        last = raw.parse()
        assert last.choices[0].message.content == text
    assert raw.headers["x-switchboard-hidden"] == "4"
    # The provider counts words. It got one for each value, not three for the phone number.
    assert last.usage.prompt_tokens == 5


def test_a_dead_provider_is_paused_and_the_backup_answers_at_once(admin, client):
    times = []
    for _ in range(3):
        started = time.perf_counter()
        client.chat.completions.create(model="fake-with-backup", messages=MESSAGES)
        times.append(time.perf_counter() - started)
    assert provider_status(admin, "fake_down") == "paused"
    assert times[2] < 0.1  # no retries and no waits


def test_a_paused_provider_is_used_again_once_it_works(admin, client):
    """Takes as long as one pause, because this waits for the real one."""
    for _ in range(2):
        with pytest.raises(openai.InternalServerError):
            client.chat.completions.create(model="fake-500", messages=MESSAGES)
    with pytest.raises(openai.InternalServerError) as caught:
        client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert (caught.value.status_code, caught.value.code) == (503, "provider_paused")
    assert provider_status(admin, "fake") == "paused"

    time.sleep(int(caught.value.response.headers["retry-after"]))
    assert client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    assert provider_status(admin, "fake") == "ok"


def test_the_dashboard_counts_a_request(admin):
    created = admin.post("/admin/keys", json={"name": "e2e dashboard"}).json()
    client = sdk(created["key"])
    client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    with pytest.raises(openai.BadRequestError):
        client.chat.completions.create(model="no-such-model", messages=[])
    time.sleep(0.5)  # logs are written after the reply
    params = {"period": "24h", "time_zone": "Asia/Calcutta"}
    usage = admin.get("/admin/usage", params=params).raise_for_status().json()
    [row] = [row for row in usage["by_key"] if row["key_id"] == created["id"]]
    assert (row["name"], row["requests"], row["errors"]) == ("e2e dashboard", 2, 1)
    assert Decimal(row["cost_usd"]) > 0
    assert len(usage["over_time"]) == 24
    admin.delete(f"/admin/keys/{created['id']}")


def test_the_dashboard_page_is_public_but_its_numbers_are_not(admin):
    assert "Switchboard" in httpx.get(f"{GATEWAY}/dashboard/").text
    assert httpx.get(f"{GATEWAY}/admin/usage").status_code == 401
    assert admin.get("/admin/usage", params={"period": "1y"}).status_code == 400
    assert admin.get("/admin/usage", params={"time_zone": "Mars/Base"}).status_code == 400


def test_the_demo_works_without_a_key_and_is_not_logged(admin):
    def requests():
        return admin.get("/admin/usage?period=24h").json()["totals"]["requests"]

    before = requests()
    with httpx.Client(base_url=GATEWAY) as visitor:
        page = visitor.get("/", follow_redirects=True)
        assert (page.status_code, page.url.path) == (200, "/demo")
        body = {"question": "Is 98765 43210 yours?", "broken": True, "visitor": str(uuid.uuid4())}
        reply = visitor.post("/demo/ask", json=body).raise_for_status().text
    assert reply.count('"step": "failed"') == 3
    assert '"provider": "backup", "received": "Is [PHONE_1] yours?"' in reply
    assert '"step": "finished"' in reply
    time.sleep(1)
    assert requests() == before


def test_the_metrics_agree_with_the_dashboard(admin, client):
    def counted():
        time.sleep(0.5)  # the dashboard's rows are written after the reply
        lines = admin.get("/metrics").raise_for_status().text.splitlines()
        metrics = [line for line in lines if line.startswith("switchboard_requests_total{")]
        usage = admin.get("/admin/usage", params={"period": "90d"}).json()
        return sum(float(line.split()[-1]) for line in metrics), usage["totals"]["requests"]

    metrics, dashboard = counted()
    client.chat.completions.create(model="fake-ok", messages=MESSAGES)
    list(client.chat.completions.create(model="fake-ok", messages=MESSAGES, stream=True))
    with pytest.raises(openai.NotFoundError):
        client.chat.completions.create(model="no-such-model", messages=MESSAGES)
    assert counted() == (metrics + 3, dashboard + 3)
