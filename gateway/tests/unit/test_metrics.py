"""What Prometheus gets to see. The counters are shared by all tests, so these compare before
and after."""

import pytest
from prometheus_client import REGISTRY

from app.breaker import Breaker
from app.metrics import count_request, note_pauses, result_of
from app.providers.base import ErrorKind
from app.request_log import Attempt, RequestRecord


def value(name, **labels):
    return REGISTRY.get_sample_value(f"switchboard_{name}", labels) or 0


@pytest.fixture
def added():
    """How much a counter has grown since its first use in the test."""
    before = {}

    def added(name, **labels):
        now = value(name, **labels)
        return now - before.setdefault((name, *labels.items()), now)

    return added


def record(**fields):
    fields = {"requested_model": "fast", "provider": "groq", "latency_ms": 1500} | fields
    return RequestRecord(request_id="r", status_code=200, **fields)


def test_a_reply_counts_its_time_and_tokens(added):
    where = {"model": "fast", "provider": "groq"}
    checks = [
        ("requests_total", where | {"result": "ok"}, 1),
        ("reply_seconds_sum", where, 1.5),
        ("reply_seconds_bucket", where | {"le": "1.0"}, 0),
        ("reply_seconds_bucket", where | {"le": "2.0"}, 1),
        ("first_token_seconds_sum", where, 0.25),
        ("tokens_total", where | {"direction": "input"}, 10),
        ("tokens_total", where | {"direction": "output"}, 20),
        ("provider_calls_total", {"provider": "groq", "result": "ok"}, 1),
    ]
    for name, labels, _ in checks:
        added(name, **labels)
    count_request(
        record(
            first_token_ms=250,
            prompt_tokens=10,
            completion_tokens=20,
            attempts=[Attempt("groq", "m")],
        )
    )
    assert [added(name, **labels) for name, labels, _ in checks] == [c[2] for c in checks]


def test_cached_and_failed_requests_do_not_make_a_provider_look_fast(added):
    where = {"model": "fast", "provider": "groq"}
    added("reply_seconds_count", **where)
    added("tokens_total", **where, direction="output")
    added("requests_total", **where, result="cached")
    count_request(record(cache_hit=True, completion_tokens=20))
    count_request(record(error_code="provider_timeout"))
    assert added("reply_seconds_count", **where) == 0
    assert added("tokens_total", **where, direction="output") == 0
    assert added("requests_total", **where, result="cached") == 1


def test_a_failure_that_the_fallback_hid_still_counts_for_the_provider(added):
    failed = {"provider": "groq", "result": "provider_error"}
    added("provider_calls_total", **failed)
    count_request(
        record(
            provider="openrouter",
            attempts=[Attempt("groq", "m", "provider_error"), Attempt("openrouter", "m")],
        )
    )
    assert added("provider_calls_total", **failed) == 1


def test_text_from_outside_never_becomes_a_label(added):
    unknown = {"model": "none", "provider": "none", "result": "model_not_found"}
    added("requests_total", **unknown)
    count_request(record(requested_model="typo", provider=None, error_code="model_not_found"))
    assert added("requests_total", **unknown) == 1
    invented = record(error_code="weird-1", attempts=[Attempt("groq", "m", "invalid_request")])
    assert result_of(invented) == "invalid_request"


async def test_a_paused_provider_shows_until_it_answers_again():
    breaker = Breaker("groq", max_failures=1, pause_seconds=60)
    await breaker.failed(ErrorKind.TIMEOUT)
    await note_pauses({"groq": breaker})
    assert value("provider_paused", provider="groq") == 1
    await breaker.succeeded()
    await note_pauses({"groq": breaker})
    assert value("provider_paused", provider="groq") == 0
