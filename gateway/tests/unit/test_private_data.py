"""What counts as private, and how the real values come back, also from a stream."""

import time

import pytest

from app.private_data import PrivateData, StreamRestorer, is_aadhaar
from app.schemas import ChatCompletionRequest

# Made up. The last digit is right, so it looks real.
AADHAAR = "2345 6789 0124"
PAN = "ABCPE1234F"


def hide(text):
    private = PrivateData()
    body = ChatCompletionRequest(model="m", messages=[{"role": "user", "content": text}])
    return private.hide(body).messages[0]["content"], private


def private_data(*texts):
    _, private = hide(" and ".join(texts))
    return private


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("Mail ravi.k+work@mail.example.co.in.", "Mail [EMAIL_1]."),
        ("<mailto:ravi@example.com>", "<mailto:[EMAIL_1]>"),
        ("请发到ravi@example.com谢谢", "请发到[EMAIL_1]谢谢"),
        ("Call 9876543210, please", "Call [PHONE_1], please"),
        ("Call no.98765 43210", "Call no.[PHONE_1]"),
        ("मेरा नंबर9876543210है", "मेरा नंबर[PHONE_1]है"),
        ("+91-98765-43210", "[PHONE_1]"),
        ("0091 9876 543 210", "[PHONE_1]"),
        ("wa.me/919876543210", "wa.me/[PHONE_1]"),
        ("(022) 1234 5678", "[PHONE_1]"),
        ("0484-2345678", "[PHONE_1]"),
        ("555-123-4567", "[PHONE_1]"),
        ("+1 (415) 555-2671", "[PHONE_1]"),
        ("+44 20 7946 0958", "[PHONE_1]"),
        (f"Aadhaar: {AADHAAR}", "Aadhaar: [AADHAAR_1]"),
        (AADHAAR.replace(" ", ""), "[AADHAAR_1]"),
        (f"PAN:{PAN}.", "PAN:[PAN_1]."),
        (PAN.lower(), "[PAN_1]"),
        # A line break inside JSON inside a text.
        (r'{"note": "call\n9876543210\nor\nravi@example.com"}',
         r'{"note": "call\n[PHONE_1]\nor\n[EMAIL_1]"}'),
    ],
)  # fmt: skip
def test_private_values_are_replaced_and_come_back(text, hidden):
    found, private = hide(text)
    assert found == hidden
    assert private.restore_text(found) == text


@pytest.mark.parametrize(
    "text",
    [
        "Sales in 2024 2025 2026",
        "Marks: 75 80 92 88 91",
        "Created at 1766385834, or 1766385834123",
        "It costs 9876543210.50, or 0.9876543210",
        "Card 4111 1111 1111 1111",
        "2345 6789 0123",  # like an Aadhaar number, but the last digit is wrong
        "a1b2c3d4-9876-5432-1098-a9876543210b",
        "npm install react@18.2.0",
        "ABCXE1234F",  # no PAN has an X there
        "2026-12-22 11:35:00 from 192.168.1.100",
    ],
)
def test_other_numbers_stay_readable(text):
    assert hide(text)[0] == text


def test_the_last_aadhaar_digit_is_checked():
    right = [digit for digit in "0123456789" if is_aadhaar(AADHAAR[:-1] + digit)]
    assert right == ["4"]
    assert is_aadhaar("2363")  # the example in most texts about the Verhoeff algorithm


def test_the_same_value_gets_the_same_placeholder():
    text, _ = hide("a@example.com, b@example.com, a@example.com, 9876543210")
    assert text == "[EMAIL_1], [EMAIL_2], [EMAIL_1], [PHONE_1]"


def test_a_placeholder_that_the_client_wrote_itself_is_not_mixed_up():
    text = "a@example.com wrote [EMAIL_1]"
    hidden, private = hide(text)
    assert hidden == "[EMAIL_1] wrote [EMAIL_2]"
    assert private.restore_text(hidden) == text


def test_every_text_in_a_request_is_searched_but_files_and_ids_are_kept():
    call = {"id": "9876543210", "type": "function"}
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,/9876543210+"}}
    sent = {
        "model": "m",
        "messages": [
            {"role": "system", "content": "Support: help@example.com"},
            {"role": "user", "content": [{"type": "text", "text": "I am a@example.com"}, image]},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    call | {"function": {"name": "find", "arguments": '{"by": "a@example.com"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "9876543210", "content": '{"phone": "9876543211"}'},
        ],
        "tools": [{"function": {"parameters": {"type": ["object", "null"], "id": {"x": PAN}}}}],
        "user": "a@example.com",
        "seed": 9876543210,
    }
    body = ChatCompletionRequest.model_validate(sent)
    private = PrivateData()
    hidden = private.hide(body).to_provider_body("m")

    system, user, assistant, tool = hidden["messages"]
    assert system["content"] == "Support: [EMAIL_1]"
    assert user["content"] == [{"type": "text", "text": "I am [EMAIL_2]"}, image]
    [seen] = assistant["tool_calls"]
    assert seen == call | {"function": {"name": "find", "arguments": '{"by": "[EMAIL_2]"}'}}
    assert (tool["tool_call_id"], tool["content"]) == ("9876543210", '{"phone": "[PHONE_1]"}')
    assert hidden["tools"][0]["function"]["parameters"]["id"] == {"x": "[PAN_1]"}
    assert (hidden["user"], hidden["seed"]) == ("[EMAIL_2]", 9876543210)
    assert private.restore(hidden) == sent
    assert body.to_provider_body("m") == sent  # the client's own request is unchanged


def test_long_texts_with_near_misses_stay_fast():
    started = time.perf_counter()
    for piece in ("a", "a.", "a@", "+1 1 1 1 ", "9876 5432 1 ", "x@a.a.", "[EMAIL_"):
        hide(piece * (100_000 // len(piece)))
    assert time.perf_counter() - started < 2  # about 0.1 seconds, unless a pattern goes back a lot


def piece(text, index=0, finish_reason=None):
    choice = {"index": index, "delta": {"content": text}, "finish_reason": finish_reason}
    return {"id": "c", "choices": [choice]}


END = {"id": "c", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


def restored(private, *chunks):
    restorer = StreamRestorer(private)
    return [out for chunk in chunks for out in restorer.restore(chunk)]


def texts(chunks, index=0):
    choices = [choice for chunk in chunks for choice in chunk["choices"]]
    return [c["delta"]["content"] for c in choices if c["index"] == index and c["delta"]]


def test_a_placeholder_can_be_cut_anywhere():
    private = private_data("a@example.com", "9876543210")
    reply = "See [1] or [EMAIL_1][PHONE_1], not [EMAIL_9]."
    for first in range(len(reply)):
        for second in range(first, len(reply)):
            pieces = [reply[:first], reply[first:second], reply[second:]]
            sent = texts(restored(private, *map(piece, pieces), END))
            assert "".join(sent) == "See [1] or a@example.com9876543210, not [EMAIL_9]."
            assert not any(text.endswith(("[E", "[EMAIL_1", "[P")) for text in sent)


def test_only_a_possible_placeholder_waits():
    private = private_data("a@example.com")
    pieces = ["Hi [", "EMA", "IL_1", "] and [", "x] [PHO", "NE_1]"]
    sent = texts(restored(private, *map(piece, pieces)))
    assert sent == ["Hi ", "", "", "a@example.com and ", "[x] [PHO", "NE_1]"]


@pytest.mark.parametrize("last", [piece("", finish_reason="stop"), END], ids=["same", "separate"])
def test_what_still_waits_at_the_end_is_sent_before_the_end(last):
    chunks = restored(private_data("a@example.com"), piece("a list: ["), last)
    assert "".join(texts(chunks)) == "a list: ["
    assert [chunk["choices"][0]["finish_reason"] for chunk in chunks][-1] == "stop"
    assert all(chunk["id"] == "c" for chunk in chunks)


def test_texts_that_arrive_at_the_same_time_are_kept_apart():
    def arguments(index, text):
        calls = [{"index": index, "function": {"arguments": text}}]
        return {"choices": [{"index": 0, "delta": {"tool_calls": calls}, "finish_reason": None}]}

    private = private_data("a@example.com", "b@example.com")
    chunks = restored(
        private,
        piece("[EMA"),
        piece("[EMAIL", index=1),
        arguments(0, '{"to": "[EMAIL'),
        arguments(1, '{"to": "['),
        piece("_2]", index=1),
        piece("IL_1]"),
        arguments(1, 'EMAIL_1]"}'),
        arguments(0, '_2]"}['),  # not valid, but nothing may get lost
        END,
        {"choices": [], "usage": {"total_tokens": 3}},
    )
    assert chunks[-1] == {"choices": [], "usage": {"total_tokens": 3}}
    assert "".join(texts(chunks, index=1)) == "b@example.com"

    content, calls = "", {0: "", 1: ""}
    for chunk in chunks[:-1]:
        [choice] = chunk["choices"]
        if choice["index"] == 0:
            content += choice["delta"].get("content", "")
            for call in choice["delta"].get("tool_calls", []):
                calls[call["index"]] += call["function"]["arguments"]
    assert content == "a@example.com"
    assert calls == {0: '{"to": "b@example.com"}[', 1: '{"to": "a@example.com"}'}
