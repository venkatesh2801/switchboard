/** Asks the gateway's demo, which tells each step it takes and sends the reply word by word. */

export type Name = "main" | "backup";

export type Step = { at_ms: number; provider: Name } & (
  | { step: "asked"; received: string }
  | { step: "failed" }
  | { step: "skipped"; seconds_left: number }
  | {
      step: "finished";
      first_word_ms: number;
      cost_usd: string;
      paused_for_seconds: number;
    }
);

/** Yields steps, and pieces of the reply as text. */
export async function* askDemo(
  question: string,
  broken: boolean,
  visitor: string,
): AsyncGenerator<Step | string> {
  const response = await fetch("/demo/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, broken, visitor }),
  }).catch(() => null);
  if (response?.status === 429) {
    const wait = response.headers.get("Retry-After") ?? "60";
    throw new Error(`Many people are using this page right now. Ask again in ${wait} s.`);
  }
  if (!response?.ok || !response.body) {
    throw new Error("The gateway did not answer. Ask again in a moment.");
  }

  let finished = false;
  for await (const event of events(response.body)) {
    if (event === "[DONE]") continue;
    const data = JSON.parse(event);
    if ("step" in data) {
      finished = data.step === "finished";
      yield data;
    } else {
      yield data.choices?.[0]?.delta?.content ?? "";
    }
  }
  if (!finished) throw new Error("The connection broke off. Ask again.");
}

async function* events(body: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read().catch(() => ({ done: true, value: undefined }));
    if (done) return;
    const parts = (rest + decoder.decode(value, { stream: true })).split("\n\n");
    rest = parts.pop()!;
    for (const part of parts) yield part.replace(/^data: /, "");
  }
}

/** Tells visitors apart, so each has their own providers to break. Made anew on every visit. */
export function newVisitor(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(18));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}
