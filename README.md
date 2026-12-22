# Switchboard

[![CI](https://github.com/venkatesh2801/switchboard/actions/workflows/ci.yml/badge.svg)](https://github.com/venkatesh2801/switchboard/actions/workflows/ci.yml)

A self-hosted, OpenAI-compatible LLM gateway. Applications call it with a key it issued. It passes the request to a model provider and logs each request with its tokens, cost and latency.

**Try it: [switchboard-0yiw.onrender.com](https://switchboard-0yiw.onrender.com)**. Break the main provider and watch the backup answer. It runs on a free plan, so the first visit can take a minute. Or [watch the demo video](docs/demo.mp4) (72 seconds, no sound).

[![The demo page after the main provider was broken: the backup provider has answered](docs/demo.png)](https://switchboard-0yiw.onrender.com)

Built so far: a public demo page, hiding private data from providers, several gateways behind a load balancer, a dashboard, Prometheus metrics, load tests, API keys with a rate limit and a monthly budget, streaming, a reply cache, retries and fallback, a circuit breaker, request logging, timeouts, a fake provider, Groq and OpenRouter.

It is in use: my legal research app, which answers questions about 481 judgments of the Supreme Court of India, sends its questions through the online gateway.

## How it works

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 320}}}%%
flowchart TB
    app["Your app, with any OpenAI SDK"]
    visitor["Visitor of the demo page"]

    subgraph gateway["Switchboard"]
        check["1. Check the API key and its rate limit"]
        hide["2. Hide private data"]
        cache["3. Look for a saved reply"]
        ask["4. Hold budget, then ask a provider<br>(retries, circuit breaker, fallback)"]
        demo["Demo with two<br>pretend providers"]
        check --> hide --> cache --> ask
    end

    postgres[("Postgres<br>keys, budgets, logs")]
    redis[("Redis<br>limits, cache, breaker")]
    groq["Groq"]
    openrouter["OpenRouter"]

    app -->|"issued key"| check
    visitor -->|"no key"| demo
    ask --> groq
    ask -.->|"if Groq fails"| openrouter
    gateway <--> postgres
    gateway <--> redis
```

- The reply takes the same way back. The private data is put back in, and a complete reply is saved for next time. The log is written after the client has its reply.
- Once a stream has started, the gateway can't switch to another provider. So it sends nothing until the provider's first real output, and up to then it can still retry or fall back.
- One gateway is enough for a start. Several share Postgres and Redis behind nginx.

## Start

Copy `.env.example` to `.env`, set `ADMIN_TOKEN`, then:

    docker compose up --build --wait

This also starts Postgres and Redis, and brings the tables up to date. Then open:

- http://localhost:8000 for the demo page
- http://localhost:8000/dashboard/ for the dashboard, which asks for your `ADMIN_TOKEN`

## Demo page

Ask a question, break the main provider, and ask again. The page shows each step the gateway takes, who answers, how long it took and what it would cost.

- Everybody can open it, so it can't reach a real provider, not even in live mode. Its two providers are pretend and live inside the gateway (`gateway/app/demo.py`). The retries, the circuit breaker, the fallback, the streaming and the hiding of private data are the same code that real requests use.
- Each visitor has their own providers to break. All visitors together can ask 120 questions a minute.
- Its circuit breaker pauses after 3 failures and for 15 seconds, so that you can watch it.
- The questions are not logged and don't show up on the dashboard.
- Each gateway remembers its own visitors. With several gateways, a pause can seem to come and go.
- `DEMO_PAGE=false` in `.env` turns it off.

## Several gateways

One gateway process can use one CPU core. To use more, start several behind a load balancer (nginx), on the same port:

    docker compose down
    docker compose -f compose.yaml -f balancer/compose.yaml up --build --wait --scale gateway=4

- They act as one. API keys, budgets and logs are in Postgres. Rate limits, cached replies and the circuit breaker are in Redis.
- nginx gives each request to the gateway with the fewest open requests. It finds new and stopped gateways within about 2 seconds.
- If a gateway can't be reached, the request goes to another one. A request that a gateway has already received is never sent twice, because a provider may be working on it. If that gateway dies, the client gets a 502.
- Gateways that start together take turns with the database migrations.

To go back to one, run the first command with both files, then start as usual:

    docker compose -f compose.yaml -f balancer/compose.yaml down
    docker compose up --wait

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

A chat request can be up to 5 MB, and a larger one gets a 413. Without a valid key, the gateway doesn't read the request at all, so strangers can't fill its memory.

## Rate limits

A new key has no limit. With one, the key may make that many chat requests in any 60 seconds, counted in Redis. Over the limit, the client gets a 429 with `Retry-After`. If Redis is down, keys with a limit get a 503 and keys without one keep working.

## Budgets

A budget is in US dollars per calendar month, in UTC. The real cost is known only after the reply, so each request first holds the most it could cost, and the hold is then replaced by the real cost. Spent plus held can't pass the budget, even with many requests at once.

- Set `max_completion_tokens` in your requests. Without it, the hold assumes the model's longest possible reply, and a small budget will refuse the request.
- If a call times out or breaks halfway, the provider may still charge for it, so the whole hold is counted as spent. The same is true if the gateway stops in the middle of a call.
- Costs come from the `model_prices` table. A key with a budget can't use a model that has no price there.

## Private data

Email addresses, phone numbers, Aadhaar numbers and PANs don't leave the gateway. The provider gets a placeholder for each, and the real value comes back in the reply:

| Who | Text |
| --- | --- |
| The client sends | `Write to ravi@example.com` |
| The provider gets | `Write to [EMAIL_1]` |
| The provider answers | `I wrote to [EMAIL_1]` |
| The client gets | `I wrote to ravi@example.com` |

- This also works in a stream, where a placeholder can arrive in two pieces. The first piece then waits for the second.
- Every text in the request is searched, also earlier messages, tool calls and their results. Images, audio and files are not.
- The cache only holds placeholders. Two questions that differ only in such a value share one saved reply, and each client gets its own value back.
- The `x-switchboard-hidden` reply header says how many values were hidden.
- It looks for patterns, so names, street addresses and numbers written as words still reach the provider. A number with 12 digits counts as Aadhaar only if its check digit is right.
- The model can't see the values, so it can't check or change them. If it writes a placeholder in another way, for example without the brackets, the client sees that instead of the value.
- It takes about 0.1 ms for every 1,000 characters. `HIDE_PRIVATE_DATA=false` in `.env` turns it off.

To see it work, ask the model `fake-echo`, which repeats your message. Then look at what it received:

    docker compose logs fake-provider

## Cache

When a key sends exactly the same request again within an hour, it gets the saved reply, for free. It still counts towards the rate limit. Keys never share replies. Errors, and replies that were cut short, are not saved.

Streamed and whole replies share the cache. A saved reply is sent as a stream if the client asks for one, all at once and in the same small pieces. A stream is saved only when it has finished, so not after a failure or if the client left early.

- The `x-switchboard-cache` reply header says `hit`, `miss` or `bypass`.
- Send `Cache-Control: no-cache` to get a new reply, for example for a "try again" button. `no-store` also keeps the reply out of the cache.
- `CACHE_TTL_SECONDS` in `.env` changes the hour. `0` turns the cache off.

## Retries and fallback

- A short failure, such as an error 500 or a refused connection, is tried again on the same provider, up to `MAX_RETRIES` extra times (2 by default). The wait grows each time and is partly random. If the provider asks for a wait of up to 2 seconds, the gateway waits that long.
- If that fails, after a timeout, or when the request is too large for the provider, the gateway asks the next model in the alias's `fallbacks` list in `gateway/config/models.toml`.
- A request the provider calls invalid does neither.
- The `x-switchboard-provider` reply header names the provider that answered. Replies from a fallback are not cached.
- With a budget, each try needs its own hold. If the budget has no room for another try, the gateway stops and returns the provider's error.

`request_logs` has one row per request. `request_attempts` has one row per provider call, including the failed ones that a retry hid.

## Circuit breaker

A provider that fails 5 times in a row is paused for 30 seconds. Requests then go straight to the fallback, without retries or a timeout first. Without a fallback, the client gets a 503 `provider_paused` with `Retry-After`. Cached replies still work.

- After the pause, one request tests the provider. If it works, the pause is over for everybody. If it fails, the next pause begins.
- Error 5xx, timeouts, broken replies and refused connections count, and each retry counts too. Rate limits, wrong keys and invalid requests don't, because the provider still answers.
- The pause is for the whole provider, not for one model. The count and the pause are in Redis, so several gateways share them and a restart doesn't end a pause. Each gateway renews its copy up to 10 times a second, so requests to a healthy provider hardly ever wait for Redis. If Redis is down, each gateway decides alone.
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

- The counters are in memory. They start again at 0 with the gateway, and each gateway has its own. Prometheus finds all of them. The dashboard reads the database, so it keeps everything.
- API keys and costs are only on the dashboard.
- Whoever runs Prometheus has your `ADMIN_TOKEN`, so only give it to one you trust.

## Fake and live mode

`PROVIDER_MODE=fake` is the default. The gateway then refuses to start if a provider address isn't local, so nothing can use real quota. `PROVIDER_MODE=live` adds the models in `gateway/config/models.live.toml` and needs `GROQ_API_KEY` and `OPENROUTER_API_KEY`. Load tests always run in fake mode.

| Name to ask for | Provider and model | If it fails |
| --- | --- | --- |
| `gpt-oss-20b` | Groq, `openai/gpt-oss-20b` | `nemotron-3.5-lightning` answers |
| `nemotron-3.5-lightning` | OpenRouter, `nvidia/nemotron-3.5-lightning:free` | The client gets the error |

- Don't send names, addresses or other private data that the gateway can't find in live mode, not even to `gpt-oss-20b`, because it can end up at the free OpenRouter model. [Its page](https://openrouter.ai/nvidia/nemotron-3.5-lightning:free) says NVIDIA logs what is sent and uses it to improve its products.
- OpenRouter allows 20 requests a minute and 50 a day on free models, or 1,000 a day after buying $10 of credits once ([limits](https://openrouter.ai/docs/api/reference/limits), checked 2026-12-22).
- A new provider needs an adapter in `gateway/app/providers/` if it differs from OpenAI's format, an entry in the models file, and a price in a migration.

Rebuild after changing any code or config.

## Online

`render.yaml` describes the setup for free plans: the gateway on [Render](https://render.com/docs/free), Postgres at [Neon](https://neon.com/pricing) and Redis at [Upstash](https://upstash.com/pricing/redis).

1. Create a Postgres project at Neon and a Redis database at Upstash, both in Singapore, and copy their addresses.
2. In Render, choose New > Blueprint and pick this repository. It asks for the two addresses and the keys of Groq and OpenRouter, and makes up an `ADMIN_TOKEN`.

What to expect from the free plans (checked 2026-12-22):

- Render stops the gateway after 15 minutes without visitors. The next one waits about a minute.
- Neon sleeps after 5 minutes. The gateway gives it 10 seconds to wake up (`DB_CONNECT_SECONDS`).
- Upstash allows 500,000 commands a month, and a rate limit check takes 7. So the demo page counts its visitors without Redis.
- Connections to both are encrypted, and the gateway checks their certificates.

It runs in live mode. Real models need a key that you issued, and the demo page uses its pretend providers only. The fake provider isn't there, so models like `fake-ok` don't answer.

## Tests

From `gateway/`:

    uv run pytest            # needs nothing running
    uv run pytest -m db      # needs Postgres and Redis from Docker Compose
    uv run pytest -m e2e     # needs the whole stack with one gateway, in fake mode

From `dashboard/`, after `npm install`:

    npm test

After every push, GitHub runs all of these, and the tests of the fake provider (`.github/workflows/ci.yml`). It uses the fake provider only, so it needs no provider keys.

## Load tests

    docker compose -f compose.yaml -f loadtest/compose.yaml run --rm --build locust

This takes about two minutes and prints the first table below. It starts its own copy of the stack, so your data and your dashboard stay as they are. To stop the copy afterwards:

    docker compose -f compose.yaml -f loadtest/compose.yaml down

It can't reach a real provider. Its network has no way out to the internet, its gateway is always in fake mode, whatever `.env` says, and has no provider keys. It also refuses to start if the gateway says it is in live mode.

**What this measures:** how much work the gateway itself can do. The fake provider answers at once, and each client asks again as soon as it has its reply. A real model needs far longer than the gateway, and its rate limit is reached far earlier. So these are not numbers for real traffic.

### One gateway

Measured on 2026-12-22 with one gateway process, in Docker Desktop on a Windows laptop (Intel Core i5-12450H, 8 cores, 12 threads). The same laptop also ran the clients, the fake provider, Postgres and Redis:

| Test | Requests per second | Average | p50 | p95 | p99 | Refused |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| One client, straight to the fake provider | 1329 | 0.7 ms | 1 ms | 1 ms | 1 ms | 0.0% |
| One client, through the gateway | 287 | 3.4 ms | 3 ms | 4 ms | 5 ms | 0.0% |
| 50 clients, straight to the fake provider | 2738 | 18.2 ms | 18 ms | 21 ms | 33 ms | 0.0% |
| 50 clients, through the gateway | 571 | 87.3 ms | 86 ms | 140 ms | 170 ms | 0.0% |
| 50 clients, replies from the cache | 1035 | 48.2 ms | 46 ms | 150 ms | 260 ms | 0.0% |
| 50 clients, streams of half a second | 97 | 530.2 ms | 520 ms | 610 ms | 660 ms | 0.0% |
| 100 clients, streams of half a second | 194 | 531.5 ms | 520 ms | 600 ms | 700 ms | 0.0% |
| 200 clients, streams of half a second | 196 | 1021.3 ms | 1000 ms | 1200 ms | 1300 ms | 0.0% |
| 400 clients, streams of half a second | 196 | 1973.2 ms | 2100 ms | 2300 ms | 2500 ms | 0.0% |

- The gateway adds about 2.7 ms to a request when it is not busy.
- One process handles about 570 requests per second, or about 1,040 from the cache. The limit is the one CPU core that a Python process can use.
- It keeps at most 100 provider connections open (`max_provider_connections` in `gateway/app/settings.py`), so about 100 streams run at the same time. With more clients, each one waits longer, and the total per second doesn't grow. If no connection is free within 2 seconds, or the database doesn't answer in time, the client gets a 503.
- All 26,117 requests of this run were in the database at the end.

### Several gateways

This starts 4 gateways behind the load balancer and sends requests from 100 clients for 15 seconds. Change the 4 to compare:

    docker compose -f compose.yaml -f loadtest/compose.yaml up --build --wait --scale gateway=4 balancer
    docker compose -f compose.yaml -f loadtest/compose.yaml run --rm --no-deps locust scale.py

On the same laptop:

| Gateways | Requests per second | p50 | p95 | Failed | In the database |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 557 | 170 ms | 220 ms | 0 | 8445 of 8445 |
| 2 | 880 | 110 ms | 190 ms | 0 | 13272 of 13272 |
| 4 | 1215 | 81 ms | 130 ms | 0 | 18302 of 18302 |

Four gateways do 2.2 times the work of one, not 4 times. They share the laptop's 8 cores with the clients, the load balancer, the fake provider, Postgres and Redis. On a cloud machine with 4 cores, two gateways did twice the work of one, and four hardly more than two, because all cores were full by then.

### When a gateway dies

With several gateways running, this sends requests for 20 seconds and tells you which gateway to stop meanwhile, in a second window:

    docker compose -f compose.yaml -f loadtest/compose.yaml run --rm --no-deps locust failover.py

On the laptop, with one of four gateways killed under full load, 26 of 23,920 requests failed: 25 in the second of the kill, which the dead gateway was working on, and one 4 seconds later. The other three took over at once, with about 1,180 instead of 1,370 replies per second at first. The speed then kept falling, to about 900. That didn't happen in the same test on a cloud machine, so it was probably the laptop slowing down under the long load.

### What the tests led to

- In a profile, about 40% of the gateway's time went to the HTTP client that calls the provider (httpx). The calls now go through aiohttp instead (`gateway/app/http_client.py`). On the laptop, 50 clients went from 377 to 571 requests per second. With 400 streaming clients, 19.2% were refused before and none now.
- Each request wrote its own log rows, and all of them competed for 5 database connections. With up to 400 clients on a cloud machine, 441 of about 5,700 requests were missing from the log or only partly there. Now the rows are written many at a time over one connection, and tried again if the database is slow.
