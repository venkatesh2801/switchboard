# Switchboard

A self-hosted, OpenAI-compatible LLM gateway. Applications call it with a key it issued. It passes the request to a model provider and logs each request with its tokens, cost and latency.

Built so far: a dashboard, Prometheus metrics, API keys with a rate limit and a monthly budget, streaming, a reply cache, retries and fallback, a circuit breaker, request logging, timeouts, a fake provider, Groq and OpenRouter.

## Start

Copy `.env.example` to `.env`, set `ADMIN_TOKEN`, then:

    docker compose up --build --wait

This also starts Postgres and Redis, and brings the tables up to date. The dashboard is then at http://localhost:8000/dashboard/ and asks for your `ADMIN_TOKEN`.

## Use

| Call | Key | Does |
| --- | --- | --- |
| `POST /v1/chat/completions` | issued key | Asks a model. |
| `GET /v1/models` | issued key | Lists the model names you can use |
| `POST /admin/keys` with `{"name": "..."}` | `ADMIN_TOKEN` | Creates a key and shows it once |
| `GET /admin/keys` | `ADMIN_TOKEN` | Lists keys with their limits and spending, without the keys themselves |
| `PATCH /admin/keys/{id}` with `{"requests_per_minute": 20, "budget_usd": 5}` | `ADMIN_TOKEN` | Sets one or both limits. `null` removes one |
| `DELETE /admin/keys/{id}` | `ADMIN_TOKEN` | Revokes a key |
| `GET /admin/providers` | `ADMIN_TOKEN` | Says which providers are paused for failing too often |
| `GET /admin/usage?period=7d&time_zone=Asia/Kolkata` | `ADMIN_TOKEN` | The dashboard's numbers for the last `24h`, `7d`, `30d` or `90d` |
| `GET /metrics` | `ADMIN_TOKEN` | Counters for Prometheus |
| `GET /health` | none | Says the process is up, and the provider mode |

Send the key as `Authorization: Bearer <key>`. The OpenAI SDK does this for you.

## Rate limits

A new key has no limit. With one, the key may make that many chat requests in any 60 seconds, counted in Redis. Over the limit, the client gets a 429 with `Retry-After`. If Redis is down, keys with a limit get a 503 and keys without one keep working.

## Budgets

A budget is in US dollars per calendar month, in UTC. The real cost is known only after the reply, so each request first holds the most it could cost, and the hold is then replaced by the real cost. Spent plus held can't pass the budget, even with many requests at once.

- Set `max_completion_tokens` in your requests. Without it, the hold assumes the model's longest possible reply, and a small budget will refuse the request.
- If a call times out or breaks halfway, the provider may still charge for it, so the whole hold is counted as spent. The same is true if the gateway stops in the middle of a call.
- Costs come from the `model_prices` table. A key with a budget can't use a model that has no price there.

## Cache

When a key sends exactly the same request again within an hour, it gets the saved reply, for free. It still counts towards the rate limit. Keys never share replies. Errors, and replies that were cut short, are not saved.

Streamed and whole replies share the cache. A saved reply is sent as a stream if the client asks for one, all at once and in the same small pieces. A stream is saved only when it has finished, so not after a failure or if the client left early.

- The `x-switchboard-cache` reply header says `hit`, `miss` or `bypass`.
- Send `Cache-Control: no-cache` to get a new reply, for example for a "try again" button. `no-store` also keeps the reply out of the cache.
- `CACHE_TTL_SECONDS` in `.env` changes the hour. `0` turns the cache off.

## Retries and fallback

- A short failure, such as an error 500 or a refused connection, is tried again on the same provider, up to `MAX_RETRIES` extra times (2 by default). The wait grows each time and is partly random. If the provider asks for a wait of up to 2 seconds, the gateway waits that long.
- If that fails, or after a timeout, the gateway asks the next model in the alias's `fallbacks` list in `gateway/config/models.toml`.
- A request the provider calls invalid does neither.
- The `x-switchboard-provider` reply header names the provider that answered. Replies from a fallback are not cached.
- With a budget, each try needs its own hold. If the budget has no room for another try, the gateway stops and returns the provider's error.

`request_logs` has one row per request. `request_attempts` has one row per provider call, including the failed ones that a retry hid.

## Circuit breaker

A provider that fails 5 times in a row is paused for 30 seconds. Requests then go straight to the fallback, without retries or a timeout first. Without a fallback, the client gets a 503 `provider_paused` with `Retry-After`. Cached replies still work.

- After the pause, one request tests the provider. If it works, the pause is over for everybody. If it fails, the next pause begins.
- Error 5xx, timeouts, broken replies and refused connections count, and each retry counts too. Rate limits, wrong keys and invalid requests don't, because the provider still answers.
- The pause is for the whole provider, not for one model. The count is kept in memory, so it starts again when the gateway restarts, and several gateways would each keep their own.
- `BREAKER_FAILURES` and `BREAKER_PAUSE_SECONDS` in `.env` change the numbers. `BREAKER_FAILURES=0` turns it off.

## Streaming

With `"stream": true` the reply arrives word by word, as with OpenAI.

- The gateway passes nothing on until the provider sends its first real output. A failure before that is retried or goes to a fallback, and the client sees nothing of it.
- After the first output it is too late to switch, because another model would write a different reply. The client then gets an error event and no `[DONE]`, and the OpenAI SDK raises an `APIError`. The status is already 200 by then, so look at `error_code` in `request_logs`.
- If the client disconnects, the gateway drops the call to the provider and logs `client_disconnected`. The provider may still charge, so the whole budget hold is counted as spent.
- `first_token_ms` in `request_logs` is the time until the first real output, including retries.
- `FIRST_TOKEN_TIMEOUT_SECONDS` (30) and `STREAM_TIMEOUT_SECONDS` (300, counted from the first output) in `.env` set the limits.

## Dashboard

Usage, cost, failures and speed for each key, model and provider, and who answered whose requests. The gateway serves the page, so there is nothing else to run. The page itself is public but holds no data. Every number needs `ADMIN_TOKEN`, which the browser forgets when the tab closes.

- A request has failed if the client did not get its reply, also if the client caused it, for example with a wrong key. Clients that left early don't count.
- Speed only covers replies that a provider finished. Cached replies and errors are much faster and would hide a slow provider.
- The provider table counts every call, so it also shows failures that a retry or a fallback made good.
- A request with an unknown price or token count adds nothing to the cost.

The code is in `dashboard/` (React, TypeScript, Vite). To work on it, start the gateway as above, then run `npm install` and `npm run dev` in that folder.

## Metrics

`GET /metrics` gives the gateway's counters in the format of [Prometheus](https://prometheus.io), a tool that reads them every few seconds, draws graphs and can send alerts. To run Prometheus next to the gateway:

    docker compose --profile monitoring up --build --wait

It is then at http://localhost:9090. To stop only Prometheus: `docker compose stop prometheus`.

| Metric | Says |
| --- | --- |
| `switchboard_requests_total` | Requests by model, provider and result: `ok`, `cached` or an error code |
| `switchboard_requests_in_progress` | Requests being answered right now |
| `switchboard_reply_seconds` | Time until the whole reply was sent, as a histogram |
| `switchboard_first_token_seconds` | Time until the first words of a streamed reply, as a histogram |
| `switchboard_tokens_total` | Tokens by model, provider and direction: `input` or `output` |
| `switchboard_provider_calls_total` | Calls to each provider by result, with the failures that a retry or a fallback made good |
| `switchboard_provider_paused` | 1 from the moment the circuit breaker pauses the provider until it answers again |

Memory, CPU time and open connections of the process are there too. Two queries to start with:

    sum by (result) (rate(switchboard_requests_total[1m]))
    histogram_quantile(0.95, sum by (le, provider) (rate(switchboard_reply_seconds_bucket[5m])))

The first is the number of requests per second for each result. The second is the time in which 95% of the replies are done.

- The counters are in memory. They start again at 0 with the gateway, and several gateways would each have their own. The dashboard reads the database, so it keeps everything.
- API keys and costs are only on the dashboard.
- Whoever runs Prometheus has your `ADMIN_TOKEN`, so only give it to one you trust.

## Fake and live mode

`PROVIDER_MODE=fake` is the default. The gateway then refuses to start if a provider address isn't local, so nothing can use real quota. `PROVIDER_MODE=live` adds the models in `gateway/config/models.live.toml` and needs `GROQ_API_KEY` and `OPENROUTER_API_KEY`. Load tests must stay in fake mode.

| Name to ask for | Provider and model | If it fails |
| --- | --- | --- |
| `gpt-oss-20b` | Groq, `openai/gpt-oss-20b` | `nemotron-3.5-lightning` answers |
| `nemotron-3.5-lightning` | OpenRouter, `nvidia/nemotron-3.5-lightning:free` | The client gets the error |

- Don't send private data in live mode, not even to `gpt-oss-20b`, because it can end up at the free OpenRouter model. [Its page](https://openrouter.ai/nvidia/nemotron-3.5-lightning:free) says NVIDIA logs what is sent and uses it to improve its products.
- OpenRouter allows 20 requests a minute and 50 a day on free models, or 1,000 a day after buying $10 of credits once ([limits](https://openrouter.ai/docs/api/reference/limits), checked 2026-12-22).
- A new provider needs an adapter in `gateway/app/providers/` if it differs from OpenAI's format, an entry in the models file, and a price in a migration.

Rebuild after changing any code or config.

## Tests

From `gateway/`:

    uv run pytest            # needs nothing running
    uv run pytest -m db      # needs Postgres and Redis from Docker Compose
    uv run pytest -m e2e     # needs the whole stack, in fake mode

From `dashboard/`, after `npm install`:

    npm test
