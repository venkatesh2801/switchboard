import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "../src/App";
import { metrics, report } from "./report";

let answer: (path: string) => Response;
let asked: { path: string; token: string }[];

beforeEach(() => {
  asked = [];
  answer = (path) => {
    const { usage, keys, providers } = report();
    if (path.startsWith("/admin/usage")) return Response.json(usage);
    return Response.json(path === "/admin/keys" ? keys : providers);
  };
  vi.stubGlobal("fetch", async (path: string, { headers }: { headers: Record<string, string> }) => {
    asked.push({ path, token: headers.Authorization! });
    return answer(path);
  });
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    disconnect() {}
  });
});

afterEach(() => {
  cleanup();
  sessionStorage.clear();
});

function signIn() {
  render(<App />);
  fireEvent.change(screen.getByLabelText("Admin token"), { target: { value: " secret " } });
  fireEvent.click(screen.getByText("Open dashboard"));
}

test("nothing is asked for before the token is typed", () => {
  render(<App />);
  expect(asked).toEqual([]);
});

test("shows the numbers after signing in", async () => {
  signIn();
  const keys = (await screen.findByText("API keys")).closest("section")!;
  expect(within(keys).getByText("$1.25 of $5.00")).toBeTruthy();
  expect(within(keys).getByText("rag-app")).toBeTruthy();
  expect(screen.getAllByText("paused for 12 s")).toHaveLength(2);
  expect(screen.getByText("95% within 1.9 s")).toBeTruthy();
  expect(asked.map(({ token }) => token)).toEqual(Array(3).fill("Bearer secret"));
  expect(sessionStorage).toHaveLength(1);
});

test("a wrong token goes back to the sign-in page and is forgotten", async () => {
  answer = () => Response.json({}, { status: 401 });
  signIn();
  expect((await screen.findByRole("alert")).textContent).toContain("did not accept that token");
  expect(sessionStorage).toHaveLength(0);
});

test("choosing another period asks again, and an error keeps the old numbers", async () => {
  signIn();
  await screen.findByText("API keys");
  answer = () => Response.json({ error: { message: "The database is down" } }, { status: 503 });
  fireEvent.click(screen.getByLabelText("30 days"));
  expect((await screen.findByRole("alert")).textContent).toBe("The database is down");
  expect(asked.at(3)!.path).toContain("period=30d");
  expect(screen.getByText("API keys")).toBeTruthy();
});

test("without requests it says how to send one", async () => {
  const normal = answer;
  answer = (path) =>
    path.startsWith("/admin/usage")
      ? Response.json({ ...report().usage, totals: metrics })
      : normal(path);
  signIn();
  expect(await screen.findByText("No requests in this time")).toBeTruthy();
});

test("the arrow keys read a chart step by step", async () => {
  signIn();
  const chart = await screen.findByLabelText(/^Requests per day/);
  const section = chart.closest("section")!;
  fireEvent.focus(chart);
  expect(within(section).getByText("7", { selector: "strong" })).toBeTruthy();
  fireEvent.keyDown(chart, { key: "ArrowLeft" });
  expect(within(section).getAllByText("0", { selector: "strong" })).toHaveLength(3);
});
