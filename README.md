# Switchboard

A self-hosted, OpenAI-compatible LLM gateway. Applications call it with a key it issued. It passes the request to a model provider and logs each request with its tokens, cost and latency.

Built so far: API keys with a rate limit, request logging, timeouts, a fake provider and Groq. There is no budget yet, so don't deploy it.

## Start

Copy `.env.example` to `.env`, set `ADMIN_TOKEN`, then:

    docker compose up --build --wait

This also starts Postgres and Redis, and brings the tables up to date.

## Use

| Call | Key | Does |
| --- | --- | --- |
| `POST /v1/chat/completions` | issued key | Asks a model. No streaming yet |
| `GET /v1/models` | issued key | Lists the model names you can use |
| `POST /admin/keys` with `{"name": "..."}` | `ADMIN_TOKEN` | Creates a key and shows it once |
| `GET /admin/keys` | `ADMIN_TOKEN` | Lists keys, without the keys themselves |
| `PATCH /admin/keys/{id}` with `{"requests_per_minute": 20}` | `ADMIN_TOKEN` | Sets the key's rate limit. `null` removes it |
| `DELETE /admin/keys/{id}` | `ADMIN_TOKEN` | Revokes a key |
| `GET /health` | none | Says the process is up, and the provider mode |

Send the key as `Authorization: Bearer <key>`. The OpenAI SDK does this for you.

## Rate limits

A new key has no limit. With one, the key may make that many chat requests in any 60 seconds, counted in Redis. Over the limit, the client gets a 429 with `Retry-After`. If Redis is down, keys with a limit get a 503 and keys without one keep working.

## Fake and live mode

`PROVIDER_MODE=fake` is the default. The gateway then refuses to start if a provider address isn't local, so nothing can use real quota. `PROVIDER_MODE=live` adds the models in `gateway/config/models.live.toml` and needs `GROQ_API_KEY`. Load tests must stay in fake mode.

Rebuild after changing any code or config.

## Tests

From `gateway/`:

    uv run pytest            # needs nothing running
    uv run pytest -m db      # needs Postgres and Redis from Docker Compose
    uv run pytest -m e2e     # needs the whole stack, in fake mode
