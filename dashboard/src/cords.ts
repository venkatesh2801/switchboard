import type { Provider, Report, Route } from "./api";

/** Who called, who answered, and the cords between them. */

export interface Caller {
  id: string;
  name: string;
  requests: number;
}

export interface Destination extends Caller {
  kind: "provider" | "cache" | "failed";
  provider?: Provider;
}

export interface Cord {
  from: string;
  to: string;
  kind: Destination["kind"];
  requests: number;
}

const SHOWN_CALLERS = 6;
const OTHERS = "others";

export function connect({ usage, providers }: Report): {
  callers: Caller[];
  destinations: Destination[];
  cords: Cord[];
} {
  // With one caller too many, showing it takes the same room as "1 other key".
  const all = usage.by_key;
  const shown = all.length > SHOWN_CALLERS + 1 ? all.slice(0, SHOWN_CALLERS) : all;
  const callers = shown.map((key) => ({
    id: callerId(key.key_id),
    name: key.name ?? "No valid key",
    requests: key.requests,
  }));
  const rest = all.slice(shown.length);
  if (rest.length > 0) {
    callers.push({ id: OTHERS, name: `${rest.length} other keys`, requests: sum(rest) });
  }

  const cords = new Map<string, Cord>();
  for (const route of usage.routes) {
    const known = callers.some((caller) => caller.id === callerId(route.key_id));
    const from = known ? callerId(route.key_id) : OTHERS;
    const { id: to, kind } = destinationOf(route);
    const cord = cords.get(`${from} ${to}`) ?? { from, to, kind, requests: 0 };
    cord.requests += route.requests;
    cords.set(`${from} ${to}`, cord);
  }

  // A provider without calls is listed too, because it may be somebody's backup.
  const names = new Set(providers.map((provider) => provider.name));
  for (const route of usage.routes) if (route.provider) names.add(route.provider);
  const destinations: Destination[] = [...names].map((name) => ({
    id: `provider ${name}`,
    name,
    kind: "provider",
    provider: providers.find((provider) => provider.name === name),
    requests: requestsTo(`provider ${name}`),
  }));
  destinations.sort((a, b) => b.requests - a.requests);
  destinations.push(
    { id: "cache", name: "Reply cache", kind: "cache", requests: requestsTo("cache") },
    { id: "failed", name: "Failed", kind: "failed", requests: requestsTo("failed") },
  );
  return { callers, destinations, cords: [...cords.values()] };

  function requestsTo(id: string): number {
    return sum([...cords.values()].filter((cord) => cord.to === id));
  }
}

function callerId(keyId: number | null): string {
  return `key ${keyId}`;
}

function destinationOf(route: Route): { id: string; kind: Destination["kind"] } {
  if (route.failed) return { id: "failed", kind: "failed" };
  if (route.cache_hit) return { id: "cache", kind: "cache" };
  return { id: `provider ${route.provider}`, kind: "provider" };
}

function sum(items: { requests: number }[]): number {
  return items.reduce((total, item) => total + item.requests, 0);
}
