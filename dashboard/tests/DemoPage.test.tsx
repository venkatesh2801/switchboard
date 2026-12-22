import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Step } from "../src/askDemo";
import { DemoPage, explain } from "../src/DemoPage";

let sent: { question: string; broken: boolean; visitor: string }[];
let answer: () => Response;

const asked = (provider: "main" | "backup", at_ms: number, received = "Why?"): Step => ({
  step: "asked",
  provider,
  at_ms,
  received,
});
const finished = (provider: "main" | "backup", paused_for_seconds = 0): Step => ({
  step: "finished",
  provider,
  at_ms: 2200,
  first_word_ms: 300,
  cost_usd: "0.00008400",
  paused_for_seconds,
});
const word = (content: string) => ({ choices: [{ index: 0, delta: { content } }] });

/** The events, cut in the middle of a letter of 3 bytes, as a network may do. */
function stream(...events: object[]): Response {
  const text = events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("");
  const bytes = new TextEncoder().encode(text);
  const cut = new TextEncoder().encode(text.slice(0, text.indexOf("“"))).length + 1;
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(bytes.slice(0, cut));
      controller.enqueue(bytes.slice(cut));
      controller.close();
    },
  });
  return new Response(body);
}

beforeEach(() => {
  sent = [];
  answer = () => stream(asked("main", 0), word("You asked"), word(" “Why?”"), finished("main"));
  vi.stubGlobal("fetch", async (_: string, { body }: { body: string }) => {
    sent.push(JSON.parse(body));
    return answer();
  });
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    disconnect() {}
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

async function ask(question = "Why?") {
  fireEvent.change(screen.getByLabelText("Your question"), { target: { value: question } });
  await act(async () => fireEvent.click(screen.getByText("Ask")));
}

test("shows the reply with its time and cost", async () => {
  render(<DemoPage />);
  await ask();
  expect(await screen.findByText("You asked “Why?”")).toBeTruthy();
  expect(screen.getByText("300 ms")).toBeTruthy();
  expect(screen.getByText("$0.000084")).toBeTruthy();
  expect(sent[0]).toMatchObject({ question: "Why?", broken: false });
  expect(sent[0]!.visitor).toMatch(/^[0-9a-f]{36}$/);
});

test("a broken provider is reported, and its pause counts down", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  render(<DemoPage />);
  fireEvent.click(screen.getByText("Break the main provider"));
  expect(screen.getByText("broken")).toBeTruthy();
  answer = () =>
    stream(
      asked("main", 0),
      { step: "failed", provider: "main", at_ms: 300 },
      asked("backup", 300),
      word("“Hi”"),
      finished("backup", 15),
    );
  await ask();
  expect(sent[0]!.broken).toBe(true);
  expect(screen.getByText("paused for 15 s")).toBeTruthy();
  act(() => vi.advanceTimersByTime(5000));
  expect(screen.getByText("paused for 10 s")).toBeTruthy();
  fireEvent.click(screen.getByText("Repair the main provider"));
  act(() => vi.advanceTimersByTime(10_000));
  expect(screen.getByText("the next question tests it")).toBeTruthy();

  answer = () => stream(asked("main", 0), word("“Hi”"), finished("main"));
  await ask();
  expect(screen.getAllByText("working")).toHaveLength(2);
  const table = screen.getByRole("table");
  expect(within(table).getByText("Failed once")).toBeTruthy();
  expect(within(table).getByText("Worked")).toBeTruthy();
});

test("shows what the provider got instead of private data", async () => {
  answer = () => stream(asked("main", 0, "Call [PHONE_1]"), word("“ok”"), finished("main"));
  render(<DemoPage />);
  await ask("Call 98765 43210");
  expect(screen.getByText(/only saw “Call \[PHONE_1\]”/)).toBeTruthy();
});

test.each([
  [() => new Response(null, { status: 429, headers: { "Retry-After": "8" } }), "again in 8 s"],
  [() => new Response(null, { status: 502 }), "did not answer"],
  [() => stream(asked("main", 0), word("Half a “rep")), "broke off"],
])("problem %# is explained, and asking again works", async (problem, message) => {
  render(<DemoPage />);
  const works = answer;
  answer = problem;
  await ask();
  expect(screen.getByRole("alert").textContent).toContain(message);
  answer = works;
  await ask();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("You asked “Why?”")).toBeTruthy();
});

test("the steps are told in words", () => {
  const failed = (at_ms: number): Step => ({ step: "failed", provider: "main", at_ms });
  const steps = [asked("main", 0), failed(300), asked("main", 400), failed(700)];
  const texts = (list: Step[]) => explain(list).map((line) => line.text);
  expect(texts([...steps, asked("backup", 700), finished("backup", 14)])).toEqual([
    "Asks the main provider",
    "The main provider fails",
    "Tries the main provider again",
    "The main provider fails",
    "Pauses the main provider, so the next questions don't have to wait for it",
    "Asks the backup provider",
    "The reply is complete",
  ]);
  const skipped: Step = { step: "skipped", provider: "main", at_ms: 0, seconds_left: 9 };
  expect(texts([skipped, asked("backup", 0)])[0]).toBe(
    "Skips the main provider, because it is paused",
  );
});
