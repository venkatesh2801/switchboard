"""How high a hold is. Too low would let a request pass the budget."""

from decimal import Decimal

import pytest

from app.budget import Price, most_input_tokens, most_output_tokens


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({}, 1000),
        ({"max_completion_tokens": 50}, 50),
        ({"max_tokens": 50}, 50),
        ({"max_completion_tokens": 50, "max_tokens": 80}, 80),
        ({"max_completion_tokens": 9999}, 1000),
        ({"max_completion_tokens": None}, 1000),
        ({"max_completion_tokens": -5}, 1000),
        ({"max_completion_tokens": "50"}, 1000),
        ({"max_completion_tokens": 50, "n": 3}, 150),
    ],
)
def test_output_tokens(body, expected):
    assert most_output_tokens(body, model_maximum=1000) == expected


def test_input_counts_bytes_not_letters():
    def tokens(text):
        return most_input_tokens({"messages": [{"role": "user", "content": text}]})

    assert tokens("வணக்கம்") - tokens("") == len("வணக்கம்".encode())
    assert tokens("a \ud800 b")  # a broken character must not crash it


def test_cost_has_the_databases_precision():
    price = Price(Decimal("0.17"), Decimal("0.36"))
    assert price.cost(77, 210) == Decimal("0.00008869")
