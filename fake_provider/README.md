# Fake provider

Looks like OpenAI's chat completions API. The model name picks what happens.

| Model | What the client sees |
| --- | --- |
| `fake-ok` | Normal reply, streamed or not |
| `fake-echo` | Your last message, in pieces of 4 characters if streamed. It also prints the message to its log |
| `fake-429` | HTTP 429 with `Retry-After: 1` |
| `fake-500` | HTTP 500 with an OpenAI error body |
| `fake-flaky` | For the same messages: HTTP 500 twice, then a normal reply, then again from the start |
| `fake-not-json` | HTTP 200 with an HTML body |
| `fake-midstream-error` | With `stream: true`: three words, then an error event. Without: HTTP 500 |
| `fake-midstream-cut` | With `stream: true`: three words, then the connection drops. Without: HTTP 500 |
| `fake-timeout` | Connects, then silence for 60 s, then a normal reply |
| `fake-slow-first-token` | With `stream: true`: headers at once, first token after 3 s. Without: whole reply after 3 s |

Any other model name gets a 404.

Connection refused has no model name. Point the client at a port with no
listener, or stop this server.

    uv sync
    uv run uvicorn app.main:app --port 9000     # terminal 1
    uv run python demo.py                  # terminal 2: triggers everything
    uv run pytest

Change the delays with `FAKE_HANG_SECONDS`, `FAKE_SLOW_SECONDS` and `FAKE_TOKEN_GAP_SECONDS`.

Token counts are word counts, and the reply is always the same ten words unless
the client sets a lower output limit.
