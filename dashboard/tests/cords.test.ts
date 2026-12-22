import { expect, test } from "vitest";
import { connect } from "../src/cords";
import { key, report } from "./report";

test("each request goes to the provider, the cache or the failed ones", () => {
  const { callers, destinations, cords } = connect(report());
  expect(callers.map(({ name, requests }) => [name, requests])).toEqual([["rag-app", 10]]);
  expect(destinations.map(({ name, requests }) => [name, requests])).toEqual([
    ["groq", 7],
    ["openrouter", 0], // the backup is on the board, also when nobody needed it
    ["Reply cache", 2],
    ["Failed", 1],
  ]);
  expect(cords).toHaveLength(3);
});

test("many keys are folded into one, and no request is lost", () => {
  const { usage, ...rest } = report();
  usage.by_key = [9, 8, 7, 6, 5, 4, 3, 2].map((requests, i) => key(i || null, requests));
  usage.routes = usage.by_key.map(({ key_id, requests }) => ({
    key_id,
    provider: "groq",
    cache_hit: false,
    failed: false,
    requests,
  }));
  const { callers, cords } = connect({ usage, ...rest });
  expect(callers.map(({ name }) => name)).toEqual([
    ...["No valid key", "app-1", "app-2", "app-3", "app-4", "app-5"],
    "2 other keys",
  ]);
  expect(cords.at(-1)).toMatchObject({ from: "others", requests: 5 });
});
