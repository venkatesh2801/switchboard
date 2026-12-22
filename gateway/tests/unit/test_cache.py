"""Which requests count as the same, and which replies are worth keeping."""

import pytest

from app.cache import cache_key, is_complete
from app.catalog import ModelAlias

ALIAS = ModelAlias(provider="fake", provider_model="fake-ok", max_output_tokens=10)
BODY = {"model": "fake-ok", "messages": [{"role": "user", "content": "hi"}], "temperature": 0}
KEY = cache_key(1, ALIAS, BODY)


@pytest.mark.parametrize(
    "same",
    [dict(reversed(BODY.items())), BODY | {"stream": True, "stream_options": {}}],
    ids=["field-order", "delivery"],
)
def test_the_same_question(same):
    assert cache_key(1, ALIAS, same) == KEY


@pytest.mark.parametrize(
    "change",
    [
        {"temperature": 1},
        {"max_completion_tokens": 5},
        {"messages": [{"role": "system", "content": "hi"}]},
        {"a_field_from_next_year": True},
    ],
)
def test_a_different_question(change):
    assert cache_key(1, ALIAS, BODY | change) != KEY


def test_another_key_or_provider_is_different():
    other = ModelAlias(provider="groq", provider_model="fake-ok", max_output_tokens=10)
    assert len({KEY, cache_key(2, ALIAS, BODY), cache_key(1, other, BODY)}) == 3


@pytest.mark.parametrize(
    ("choices", "expected"),
    [
        ([{"finish_reason": "stop"}], True),
        ([{"finish_reason": "tool_calls"}], True),
        ([{"finish_reason": "length"}], False),
        ([{"finish_reason": "stop"}, {"finish_reason": "length"}], False),
        ([{}], False),
        ([], False),
        (None, False),
    ],
)
def test_only_complete_replies_are_kept(choices, expected):
    assert is_complete({"choices": choices}) is expected
