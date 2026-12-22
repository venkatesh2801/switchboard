import type { KeyUsage, Metrics, Report } from "../src/api";

export const metrics: Metrics = {
  requests: 0,
  errors: 0,
  cache_hits: 0,
  rescued: 0,
  input_tokens: 0,
  output_tokens: 0,
  cost_usd: "0",
  latency_ms: null,
};

export function key(id: number | null, requests: number): KeyUsage {
  return { ...metrics, key_id: id, name: id === null ? null : `app-${id}`, requests };
}

/** One day with ten requests: seven answered by Groq, two from the cache and one failed. */
export function report(): Report {
  const busy: Metrics = {
    ...metrics,
    requests: 10,
    errors: 1,
    cache_hits: 2,
    cost_usd: "0.000025",
    latency_ms: { p50: 600, p95: 1900, p99: 2500 },
  };
  return {
    usage: {
      since: "2026-12-21T00:00:00Z",
      step: "day",
      totals: busy,
      over_time: [
        { ...metrics, start: "2026-12-21T00:00:00" },
        { ...busy, start: "2026-12-22T00:00:00" },
      ],
      by_key: [{ ...busy, key_id: 1, name: "rag-app" }],
      by_model: [{ ...busy, model: "gpt-oss-20b" }],
      by_provider: [
        { provider: "groq", calls: 9, failed_calls: 2, cost_usd: "0.000025", latency_ms: null },
      ],
      by_error: [{ code: "timeout", requests: 1 }],
      routes: [
        { key_id: 1, provider: "groq", cache_hit: false, failed: false, requests: 7 },
        { key_id: 1, provider: null, cache_hit: true, failed: false, requests: 2 },
        { key_id: 1, provider: null, cache_hit: false, failed: true, requests: 1 },
      ],
    },
    keys: [{ id: 1, budget_usd: "5", spent_usd: "1.25" }],
    providers: [
      { name: "openrouter", status: "ok", paused_for_seconds: 0 },
      { name: "groq", status: "paused", paused_for_seconds: 11.2 },
    ],
  };
}
