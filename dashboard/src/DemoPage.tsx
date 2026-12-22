import { useEffect, useRef, useState, type FormEvent } from "react";
import { askDemo, newVisitor, type Name, type Step } from "./askDemo";
import { Jack, JACK } from "./Connections";
import { duration, money } from "./format";
import { useWidth } from "./useWidth";

const NAMES: Record<Name, string> = { main: "Main provider", backup: "Backup provider" };
const PRIVATE_EXAMPLE = "My number is 98765 43210. Can you call me?";
const ROW = 108; // the height of one provider on the board

interface Ask {
  question: string;
  steps: Step[];
  reply: string;
  problem?: string;
}

export function DemoPage() {
  const [visitor] = useState(newVisitor);
  const [question, setQuestion] = useState("What does a circuit breaker do?");
  const [broken, setBroken] = useState(false);
  const [asks, setAsks] = useState<Ask[]>([]);
  const [asking, setAsking] = useState(false);
  const [pausedUntil, setPausedUntil] = useState(0);
  const secondsLeft = useSecondsLeft(pausedUntil);

  const last = asks.at(-1);
  const wasPaused = pausedUntil > 0; // until a call to the main provider works again

  async function ask(event: FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (!text || asking) return;
    setAsking(true);
    let current: Ask = { question: text, steps: [], reply: "" };
    const update = (change: Partial<Ask>) => {
      current = { ...current, ...change };
      setAsks([...asks, current]);
    };
    update({});
    try {
      for await (const part of askDemo(text, broken, visitor)) {
        if (typeof part === "string") {
          update({ reply: current.reply + part });
          continue;
        }
        update({ steps: [...current.steps, part] });
        if (part.step === "finished") {
          const { paused_for_seconds: seconds } = part;
          setPausedUntil(seconds > 0 ? Date.now() + seconds * 1000 : 0);
        }
      }
    } catch (error) {
      update({ problem: (error as Error).message });
    }
    setAsking(false);
  }

  return (
    <div className="page demo">
      <header className="top">
        <p className="brand">
          <img src="/dashboard/icon.svg" alt="" width="28" height="28" />
          Switchboard
        </p>
        <a href="https://github.com/venkatesh2801/switchboard">Code on GitHub</a>
      </header>
      <main>
        <h1>
          Break the AI provider.
          <br />
          The app still gets its answer.
        </h1>
        <p className="intro">
          Switchboard is a gateway between an app and the AI models it uses. Ask a question, break
          the main provider, and ask again.
        </p>

        <Board
          last={last}
          asking={asking}
          status={{
            main: secondsLeft
              ? ["critical", "!", `paused for ${secondsLeft} s`]
              : wasPaused
                ? ["warning", "?", "the next question tests it"]
                : broken
                  ? ["critical", "!", "broken"]
                  : ["good", "✓", "working"],
            backup: ["good", "✓", "working"],
          }}
        >
          <button className={broken ? "repair" : "break"} onClick={() => setBroken(!broken)}>
            {broken ? "Repair the main provider" : "Break the main provider"}
          </button>
        </Board>

        <form className="ask" onSubmit={ask}>
          <label htmlFor="question">Your question</label>
          <input
            id="question"
            value={question}
            maxLength={200}
            required
            autoComplete="off"
            onChange={(event) => setQuestion(event.target.value)}
          />
          <button className="main" disabled={asking}>
            Ask
          </button>
          <p className="note">
            Or{" "}
            <button type="button" className="link" onClick={() => setQuestion(PRIVATE_EXAMPLE)}>
              use a question with a phone number
            </button>{" "}
            to see how private data is hidden.
          </p>
        </form>

        {last && <Answer ask={last} />}
        {asks.length > 1 && <Comparison asks={asks} />}

        <p className="note small-print">
          The two providers are pretend, so nothing here costs money. The costs are examples, at $1
          for a million words in and $2 for a million words out. Everything between you and them is
          the real gateway: the retries, the circuit breaker, the switch to the backup, the
          streaming and the hiding of private data.
        </p>
      </main>
    </div>
  );
}

type Status = [className: string, sign: string, text: string];

function Board(props: {
  last?: Ask;
  asking: boolean;
  status: Record<Name, Status>;
  children: React.ReactNode;
}) {
  const [space, width] = useWidth();
  const height = ROW * 2;
  const step = props.last?.steps.filter((step) => step.step !== "skipped").at(-1);
  const failed = step?.step === "failed";
  const plugged = step && !failed && !props.last?.problem ? step.provider : null;

  const [x1, y1] = [JACK, height / 2];
  const [x2, y2] = plugged
    ? [width - JACK, plugged === "main" ? ROW / 2 : ROW * 1.5]
    : [width * 0.55, height * 0.86]; // the cord hangs down
  const bend = (x2 - x1) * 0.45;
  const cord = `M${x1} ${y1} C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;

  return (
    <div className="board">
      <ul className="callers">
        <li style={{ height }}>
          <div className="end">
            <span className="end-name">Your app</span>
          </div>
        </li>
      </ul>
      <div className="cords" ref={space} style={{ height }}>
        <svg width={width} height={height} aria-hidden="true">
          <Jack x={width - JACK} y={ROW / 2} />
          <Jack x={width - JACK} y={ROW * 1.5} />
          <Jack x={x1} y={y1} />
          <g className={failed ? "patch failed" : "patch"}>
            <path d={cord} />
            <path className={props.asking && plugged ? "flow" : "flow still"} d={cord} />
            <circle r="7" style={{ transform: `translate(${x1}px, ${y1}px)` }} />
            <circle r="7" style={{ transform: `translate(${x2}px, ${y2}px)` }} />
          </g>
        </svg>
      </div>
      <ul className="destinations">
        {(["main", "backup"] as const).map((name) => {
          const [className, sign, text] = props.status[name];
          return (
            <li key={name} style={{ height: ROW }}>
              <div className="end">
                <span className="end-name">{NAMES[name]}</span>
                <span className="note">
                  <span className={`sign ${className}`} aria-hidden="true">
                    {sign}
                  </span>
                  {text}
                </span>
                {name === "main" && props.children}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Answer({ ask }: { ask: Ask }) {
  const finished = ask.steps.find((step) => step.step === "finished");
  const received = ask.steps.find((step) => step.step === "asked")?.received;
  return (
    <section aria-labelledby="answer">
      <h2 id="answer">{ask.question}</h2>
      <p className="reply" aria-live="polite" aria-busy={!finished && !ask.problem}>
        {ask.reply}
      </p>
      {ask.problem && (
        <p className="problem" role="alert">
          {ask.problem}
        </p>
      )}
      {received && received !== ask.question && (
        <p className="received">
          The provider only saw “{received}”. The gateway kept the real value and put it back into
          the reply.
        </p>
      )}
      {finished && (
        <dl className="numbers">
          <div>
            <dt>Answered by</dt>
            <dd>{NAMES[finished.provider]}</dd>
          </div>
          <div>
            <dt>First word after</dt>
            <dd>{duration(finished.first_word_ms)}</dd>
          </div>
          <div>
            <dt>Whole reply after</dt>
            <dd>{duration(finished.at_ms)}</dd>
          </div>
          <div>
            <dt>Cost</dt>
            <dd>{money(finished.cost_usd)}</dd>
          </div>
        </dl>
      )}
      {ask.steps.length > 0 && (
        <>
          <h3>What the gateway did</h3>
          <ol className="steps">
            {explain(ask.steps).map(({ at, text, failed }, index) => (
              <li key={index} className={failed ? "failed" : undefined}>
                <span className="at">{duration(at)}</span>
                {text}
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}

export function explain(steps: Step[]): { at: number; text: string; failed?: boolean }[] {
  const lastFailure = steps.findLastIndex((step) => step.step === "failed");
  const finished = steps.find((step) => step.step === "finished");
  return steps.flatMap((step, index) => {
    const at = step.at_ms;
    const name = NAMES[step.provider].toLowerCase();
    switch (step.step) {
      case "skipped":
        return [{ at, text: `Skips the ${name}, because it is paused` }];
      case "asked": {
        const before = steps.slice(0, index);
        const again = before.some((s) => s.step === "asked" && s.provider === step.provider);
        return [{ at, text: again ? `Tries the ${name} again` : `Asks the ${name}` }];
      }
      case "failed": {
        const failure = { at, text: `The ${name} fails`, failed: true };
        if (index !== lastFailure || !finished?.paused_for_seconds) return [failure];
        const pause = `Pauses the ${name}, so the next questions don't have to wait for it`;
        return [failure, { at, text: pause }];
      }
      case "finished":
        return [{ at, text: "The reply is complete" }];
    }
  });
}

/** Next to each other, the questions show what the pause is good for. */
function Comparison({ asks }: { asks: Ask[] }) {
  return (
    <section aria-labelledby="comparison">
      <h2 id="comparison">Your questions so far</h2>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>Question</th>
              <th>Main provider</th>
              <th className="number">First word after</th>
              <th className="text">Answered by</th>
              <th className="number">Cost</th>
            </tr>
          </thead>
          <tbody>
            {asks.map(({ question, steps }, index) => {
              const finished = steps.find((step) => step.step === "finished");
              const failures = steps.filter((step) => step.step === "failed").length;
              const skipped = steps.some((step) => step.step === "skipped");
              return (
                <tr key={index}>
                  <th scope="row">{question}</th>
                  <td>
                    {skipped
                      ? "Skipped"
                      : failures
                        ? `Failed ${failures === 1 ? "once" : `${failures} times`}`
                        : finished && "Worked"}
                  </td>
                  <td className="number">{finished && duration(finished.first_word_ms)}</td>
                  <td className="text">{finished && NAMES[finished.provider]}</td>
                  <td className="number">{finished && money(finished.cost_usd)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Whole seconds until a moment, counting down by itself. */
function useSecondsLeft(until: number): number {
  const [, redraw] = useState(0);
  const timer = useRef<number>(undefined);
  useEffect(() => {
    timer.current = window.setInterval(() => {
      redraw((count) => count + 1);
      if (Date.now() >= until) clearInterval(timer.current);
    }, 250);
    return () => clearInterval(timer.current);
  }, [until]);
  return Math.max(0, Math.ceil((until - Date.now()) / 1000));
}
