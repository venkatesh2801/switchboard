"""Joining the pieces of a stream, and taking a whole reply apart again."""

import pytest

from app.whole_reply import ReplyCollector, as_chunks


def chunk(delta, finish_reason=None, index=0, **fields):
    return {"choices": [{"index": index, "delta": delta, "finish_reason": finish_reason}], **fields}


def collect(*chunks):
    collector = ReplyCollector()
    for piece in chunks:
        collector.add(piece)
    return collector.whole_reply()


def test_text_reasoning_and_the_reply_details():
    details = {"id": "c1", "created": 5, "model": "m", "system_fingerprint": "f"}
    reply = collect(
        chunk({"role": "assistant", "content": ""}, **details, x_groq={"id": "r"}),
        chunk({"reasoning": "let me", "channel": "analysis"}, **details),
        chunk({"reasoning": " think"}, **details),
        chunk({"content": "வண"}, **details),
        chunk({"content": "க்கம் \n👋"}, **details),
        chunk({}, "stop", **details),
        {"choices": [], "usage": {"total_tokens": 9}, **details},
    )
    assert reply == details | {
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "வணக்கம் \n👋",
                    "reasoning": "let me think",
                },
                "logprobs": None,
                "finish_reason": "stop",
            }
        ],
        "usage": {"total_tokens": 9},
    }


def tool_part(index, arguments, **first):
    name = {"name": first.pop("name")} if first else {}
    return {"index": index, "function": name | {"arguments": arguments}, **first}


def test_two_tool_calls_that_arrive_mixed():
    reply = collect(
        chunk({"tool_calls": [tool_part(0, "", id="a", type="function", name="weather")]}),
        chunk({"tool_calls": [tool_part(1, '{"x"', id="b", type="function", name="time")]}),
        chunk({"tool_calls": [tool_part(0, '{"city":'), tool_part(1, ": 1}")]}),
        chunk({"tool_calls": [tool_part(0, ' "Chennai"}')]}),
        chunk({}, "tool_calls"),
    )
    message = reply["choices"][0]["message"]
    assert message["content"] is None
    assert message["tool_calls"] == [
        {
            "id": "a",
            "type": "function",
            "function": {"name": "weather", "arguments": '{"city": "Chennai"}'},
        },
        {"id": "b", "type": "function", "function": {"name": "time", "arguments": '{"x": 1}'}},
    ]
    assert collect(*as_chunks(reply)) == reply


def test_several_choices_stay_apart():
    reply = collect(
        chunk({"content": "b"}, index=1),
        chunk({"content": "a"}, index=0),
        chunk({"content": "B"}, "stop", index=1),
        chunk({"content": "A"}, "stop", index=0),
    )
    assert [c["message"]["content"] for c in reply["choices"]] == ["aA", "bB"]
    assert collect(*as_chunks(reply)) == reply


@pytest.mark.parametrize(
    "odd",
    [
        chunk({"audio": {"data": "..."}}),
        chunk({"tool_calls": [{"index": 0, "type": "custom"}]}),
        chunk({"tool_calls": [{"index": 0, "extra_content": {"signature": "s"}}]}),
        chunk({"tool_calls": [{"function": {}}]}),
        {"choices": [{"index": 0, "delta": {}, "logprobs": {"content": [1]}}]},
        {"choices": ["?"]},
    ],
    ids=["unknown-field", "unknown-tool", "tool-extras", "no-index", "logprobs", "nonsense"],
)
def test_what_it_does_not_understand_is_not_saved(odd):
    assert collect(chunk({"content": "a"}), odd, chunk({}, "stop")) is None


@pytest.mark.parametrize("text", ["", " two  words\n\n", "\n", "one", "a\u00a0b\tc "])
def test_no_character_is_lost_in_a_replay(text):
    reply = collect(chunk({"content": text}, "stop"))
    assert collect(*as_chunks(reply)) == reply


def test_fields_only_a_whole_reply_has_are_replayed_too():
    message = {"role": "assistant", "content": "a", "annotations": [{"url": "u"}], "audio": None}
    reply = {"choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
    deltas = [c["choices"][0]["delta"] for c in as_chunks(reply)]
    assert {"annotations": [{"url": "u"}]} in deltas
    assert not any("audio" in delta for delta in deltas)


def test_reasoning_details_are_joined_block_by_block():
    def part(index, text, **fields):
        return {"type": "reasoning.text", "index": index, "text": text, **fields}

    reply = collect(
        chunk({"reasoning": "a", "reasoning_details": [part(0, "a", id=None)]}, provider="Nvidia"),
        chunk({"reasoning": "b", "reasoning_details": [part(0, "b")]}),
        chunk({"reasoning_details": [part(0, "", signature="s"), part(1, "c")]}),
        chunk({"content": "hi"}, "stop"),
    )
    message = reply["choices"][0]["message"]
    assert (reply["provider"], message["reasoning"]) == ("Nvidia", "ab")
    assert message["reasoning_details"] == [part(0, "ab", signature="s"), part(1, "c")]
    assert collect(*as_chunks(reply)) == reply


@pytest.mark.parametrize(
    "delta",
    [
        {"content": ["a", {"type": "text"}]},
        {"reasoning_details": ["ab"]},
        {"reasoning_details": [{"type": "reasoning.text", "text": 5}]},
    ],
)
def test_text_in_an_unexpected_shape_is_not_saved(delta):
    assert collect(chunk(delta), chunk({}, "stop")) is None
