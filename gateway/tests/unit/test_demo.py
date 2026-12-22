"""The public demo: what a visitor sees, and what strangers can't do."""

import json

import httpx
import pytest
from fastapi import FastAPI
from starlette.datastructures import State

from app import attempts, demo
from app.demo import MOST_VISITORS, Demo
from app.errors import install_error_handlers
from app.main import app
from app.rate_limit import Decision
from app.request_id import RequestIdMiddleware
from app.request_log import RequestLogMiddleware
from app.routes import demo as routes
from app.settings import Settings

ANNA, BEN = "a" * 36, "b" * 36


class NoBudgets:
    async def hold(self, key, alias, body):
        assert key.budget_usd is None

    async def settle(self, hold, input_tokens, output_tokens):
        assert hold is None


class Limiter:
    def __init__(self):
        self.asked = []
        self.allowed = True

    async def check(self, key_id, limit, request_id):
        self.asked.append((key_id, limit))
        return Decision(self.allowed, 0, 0 if self.allowed else 7.5)


@pytest.fixture
def state(monkeypatch):
    async def no_wait(seconds):
        pass

    monkeypatch.setattr(attempts, "sleep", no_wait)
    monkeypatch.setattr(demo, "THINKING_SECONDS", 0)
    monkeypatch.setattr(demo, "WORD_SECONDS", 0)
    settings = Settings(database_url="unused", redis_url="unused", admin_token="x" * 16)
    state = State({"settings": settings, "budgets": NoBudgets(), "rate_limiter": Limiter()})
    state.demo = Demo(state)
    return state


@pytest.fixture
async def http(state):
    site = FastAPI()
    site.state = state
    site.add_middleware(RequestLogMiddleware)
    site.add_middleware(RequestIdMiddleware)
    install_error_handlers(site)
    site.include_router(routes.router)
    transport = httpx.ASGITransport(app=site)
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
        yield client


async def ask(http, question="Why?", broken=False, visitor=ANNA):
    body = {"question": question, "broken": broken, "visitor": visitor}
    response = await http.post("/demo/ask", json=body)
    events = [part.removeprefix("data: ") for part in response.text.split("\n\n")]
    events = [json.loads(event) for event in events if event.startswith("{")]
    steps = [event for event in events if "step" in event]
    chunks = [event for event in events if event.get("choices")]
    return steps, "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)


def told(steps):
    return [f"{step['step']} {step['provider']}" for step in steps]


async def test_a_working_provider_answers(http):
    steps, reply = await ask(http)
    assert told(steps) == ["asked main", "finished main"]
    assert reply.startswith("This is the main provider.") and "“Why?”" in reply
    finished = steps[-1]
    assert (finished["input_tokens"], finished["output_tokens"]) == (1, len(reply.split()))
    # $1 for a million words in, and $2 for a million words out.
    assert float(finished["cost_usd"]) == pytest.approx((1 + 2 * len(reply.split())) / 1_000_000)
    assert finished["first_word_ms"] <= finished["at_ms"]


async def test_a_broken_provider_is_tried_again_then_replaced_then_skipped(http, state):
    steps, reply = await ask(http, broken=True)
    tries = ["asked main", "failed main"] * 3
    assert told(steps) == [*tries, "asked backup", "finished backup"]
    assert reply.startswith("This is the backup provider.")
    assert 0 < steps[-1]["paused_for_seconds"] <= demo.PAUSE_SECONDS

    # Repairing it doesn't end the pause.
    steps, _ = await ask(http, broken=False)
    assert told(steps) == ["skipped main", "asked backup", "finished backup"]

    state.demo.breakers_of(ANNA)["main"]._pause_for(0)
    steps, _ = await ask(http, broken=False)
    assert told(steps) == ["asked main", "finished main"]
    assert steps[-1]["paused_for_seconds"] == 0


async def test_visitors_do_not_disturb_each_other(http):
    await ask(http, broken=True, visitor=ANNA)
    steps, _ = await ask(http, visitor=BEN)
    assert told(steps) == ["asked main", "finished main"]


async def test_the_provider_does_not_see_private_data(http):
    question = "Call 98765 43210"
    steps, reply = await ask(http, question, broken=True)
    assert {step["received"] for step in steps if step["step"] == "asked"} == {"Call [PHONE_1]"}
    assert question in reply


async def test_only_the_latest_visitors_are_remembered(state):
    for number in range(MOST_VISITORS + 5):
        state.demo.breakers_of(str(number))
        state.demo.breakers_of("0")  # still here, so not forgotten
    assert len(state.demo._breakers) == MOST_VISITORS
    assert "0" in state.demo._breakers
    assert "1" not in state.demo._breakers


async def test_all_visitors_share_one_limit(http, state):
    await ask(http, visitor=ANNA)
    await ask(http, visitor=BEN)
    assert state.rate_limiter.asked == [(0, 120)] * 2  # real keys start at 1
    state.rate_limiter.allowed = False
    body = {"question": "Why?", "visitor": ANNA}
    response = await http.post("/demo/ask", json=body)
    assert (response.status_code, response.headers["retry-after"]) == (429, "8")


@pytest.mark.parametrize(
    "change", [{"question": ""}, {"question": "x" * 201}, {"visitor": "me"}, {"broken": "maybe"}]
)
async def test_unexpected_input_is_refused(http, state, change):
    body = {"question": "Why?", "visitor": ANNA} | change
    assert (await http.post("/demo/ask", json=body)).status_code == 400
    assert state.demo._breakers == {}


async def test_the_page(http, tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "BUILT_PAGE", tmp_path)
    assert (await http.get("/demo")).status_code == 404  # not built
    (tmp_path / "demo.html").write_text("the demo")
    page = await http.get("/demo")
    assert page.text == "the demo"
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert (await http.get("/")).headers["location"] == "/demo"


async def test_the_demo_can_be_turned_off(http, state):
    state.settings.demo_page = False
    assert (await http.get("/demo")).status_code == 404
    body = {"question": "Why?", "visitor": ANNA}
    assert (await http.post("/demo/ask", json=body)).status_code == 404
    assert (await http.get("/")).headers["location"] == "/dashboard/"


def test_the_gateway_has_the_demo():
    assert app.url_path_for("ask") == "/demo/ask"
