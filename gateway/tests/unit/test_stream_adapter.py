"""The streaming half of the adapter's contract: chunks, or a ProviderError of the right kind."""

import httpx
import pytest

from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter

HELLO = b'data: {"choices": [{"delta": {"content": "hello"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


class Pieces(httpx.AsyncByteStream):
    def __init__(self, *pieces):
        self.pieces = pieces
        self.closed = False

    async def __aiter__(self):
        for piece in self.pieces:
            if isinstance(piece, Exception):
                raise piece
            yield piece

    async def aclose(self):
        self.closed = True


async def read(*pieces, status=200):
    """The chunks that arrived, and the error that ended the stream, if there was one."""
    body = Pieces(*pieces)
    transport = httpx.MockTransport(lambda request: httpx.Response(status, stream=body))
    chunks, error = [], None
    async with httpx.AsyncClient(transport=transport) as client:
        adapter = FakeAdapter(client, "http://fake/v1", total_timeout=5)
        try:
            async for chunk in adapter.stream_chat_completion({}):
                chunks.append(chunk)
        except ProviderError as exc:
            error = exc
    assert body.closed
    return [chunk["choices"][0]["delta"]["content"] for chunk in chunks], error


@pytest.mark.parametrize(
    "pieces",
    [
        [HELLO, HELLO, DONE],
        [HELLO + HELLO + DONE],
        [bytes([byte]) for byte in HELLO + HELLO + DONE],
        [(HELLO + HELLO + DONE).replace(b"\n", b"\r\n")],
        [b": PROCESSING\n\n", HELLO, b"event: message\nid: 1\n" + HELLO, DONE],
        [HELLO, HELLO, b"data: [DONE]"],
    ],
    ids=["one-each", "all-at-once", "byte-by-byte", "crlf", "comments", "no-last-line-ending"],
)
async def test_events_arrive_however_the_network_cuts_them(pieces):
    assert await read(*pieces) == (["hello", "hello"], None)


async def test_unusual_line_separators_inside_a_reply_are_kept():
    piece = 'data: {"choices": [{"delta": {"content": "a\u2028b\x85c"}}]}\n\n'.encode()
    assert await read(piece, DONE) == (["a\u2028b\x85c"], None)


@pytest.mark.parametrize(
    ("ending", "kind"),
    [
        ([], ErrorKind.FAILED),
        ([httpx.RemoteProtocolError("cut")], ErrorKind.FAILED),
        ([httpx.ReadTimeout("slow")], ErrorKind.TIMEOUT),
        ([b"data: {oops\n\n"], ErrorKind.FAILED),
        ([b'data: {"error": {"message": "broke", "code": "server_error"}}\n\n'], ErrorKind.FAILED),
        ([b'data: {"error": {"message": "wait", "code": 429}}\n\n'], ErrorKind.RATE_LIMITED),
        ([b'data: {"error": "broke"}\n\n'], ErrorKind.FAILED),
    ],
    ids=["no-done", "cut", "silence", "not-json", "error-event", "status-in-code", "error-text"],
)
async def test_a_stream_that_breaks_off_is_an_error(ending, kind):
    chunks, error = await read(HELLO, *ending)
    assert chunks == ["hello"]
    assert (error.kind, error.may_have_cost) == (kind, True)


async def test_an_error_status_is_read_as_usual():
    chunks, error = await read(b'{"error": {"message": "slow down"}}', status=429)
    assert (chunks, error.kind, error.message) == ([], ErrorKind.RATE_LIMITED, "slow down")
    assert error.may_have_cost is False
