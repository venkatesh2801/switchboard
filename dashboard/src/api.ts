/** What the gateway's admin routes return. Money is text there, so no digit gets lost. */

export type Period = "24h" | "7d" | "30d" | "90d";

export interface Latency {
  p50: number;
  p95: number;
  p99: number;
}

export interface Metrics {
  requests: number;
  errors: number;
  cache_hits: number;
  rescued: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: string;
  latency_ms: Latency | null;
}

export interface Step extends Metrics {
  /** Local time without a zone, because the gateway was told ours. */
  start: string;
}

export interface KeyUsage extends Metrics {
  key_id: number | null;
  name: string | null;
}

export interface ModelUsage extends Metrics {
  model: string | null;
}

export interface ProviderUsage {
  provider: string;
  calls: number;
  failed_calls: number;
  cost_usd: string;
  latency_ms: Latency | null;
}

export interface ErrorCount {
  code: string;
  requests: number;
}

export interface Route {
  key_id: number | null;
  provider: string | null;
  cache_hit: boolean;
  failed: boolean;
  requests: number;
}

export interface Usage {
  since: string;
  step: "hour" | "day";
  totals: Metrics;
  over_time: Step[];
  by_key: KeyUsage[];
  by_model: ModelUsage[];
  by_provider: ProviderUsage[];
  by_error: ErrorCount[];
  routes: Route[];
}

export interface Key {
  id: number;
  budget_usd: string | null;
  spent_usd: string | null;
}

export interface Provider {
  name: string;
  status: "ok" | "paused" | "testing";
  paused_for_seconds: number;
}

export interface Report {
  usage: Usage;
  keys: Key[];
  providers: Provider[];
}

export class WrongToken extends Error {}

export async function loadReport(token: string, period: Period): Promise<Report> {
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const query = new URLSearchParams({ period, time_zone: timeZone });
  const [usage, keys, providers] = await Promise.all([
    get<Usage>(`/admin/usage?${query}`, token),
    get<Key[]>("/admin/keys", token),
    get<Provider[]>("/admin/providers", token),
  ]);
  return { usage, keys, providers };
}

async function get<T>(path: string, token: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { headers: { Authorization: `Bearer ${token}` } });
  } catch {
    throw new Error("The gateway did not answer. Check that it is running, then refresh.");
  }
  if (response.status === 401) throw new WrongToken();
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.error?.message ?? `The gateway answered with error ${response.status}.`);
  }
  return response.json();
}
