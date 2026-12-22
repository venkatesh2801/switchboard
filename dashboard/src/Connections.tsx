import { useState } from "react";
import type { Provider, Report } from "./api";
import { connect, type Caller, type Cord } from "./cords";
import { count } from "./format";
import { useWidth } from "./useWidth";

const THICKEST = 26;

/** The board: each API key on the left, plugged into whoever answered it. */
export function Connections({ report }: { report: Report }) {
  const { callers, destinations, cords } = connect(report);
  const [picked, setPicked] = useState<string | null>(null);
  const [space, width] = useWidth();

  const row = width < 200 ? 76 : 58; // on a phone, the status needs a line of its own
  const height = Math.max(callers.length, destinations.length) * row;
  const most = Math.max(...cords.map((cord) => cord.requests));
  const names = new Map([...callers, ...destinations].map((end) => [end.id, end.name]));
  const isPicked = (cord: Cord) => picked === cord.from || picked === cord.to;

  function side(ends: Caller[], className: string) {
    return (
      <ul className={className}>
        {ends.map((end) => (
          <li key={end.id} style={{ height: height / ends.length }}>
            <button
              className={picked && !touches(end.id) ? "end dim" : "end"}
              aria-pressed={picked === end.id}
              onClick={() => setPicked(picked === end.id ? null : end.id)}
            >
              <span className="end-name">{end.name}</span>
              <span className="note">
                {count(end.requests)}
                {"provider" in end && <Status provider={end.provider as Provider | undefined} />}
              </span>
            </button>
          </li>
        ))}
      </ul>
    );
  }

  function touches(id: string) {
    return id === picked || cords.some((cord) => isPicked(cord) && [cord.from, cord.to].includes(id));
  }

  function place(ends: Caller[], id: string) {
    return ((ends.findIndex((end) => end.id === id) + 0.5) * height) / ends.length;
  }

  return (
    <section aria-labelledby="connections">
      <h2 id="connections">Who called, and who answered</h2>
      <p className="note">
        A thicker cord means more requests. Select a name to see only its cords.
      </p>
      <div className="board">
        {side(callers, "callers")}
        <div className="cords" ref={space} style={{ height }}>
          <svg width={width} height={height} role="img" aria-label="Cords. The table has the numbers.">
            {[...cords]
              .sort((a, b) => b.requests - a.requests)
              .map((cord) => {
                const [y1, y2] = [place(callers, cord.from), place(destinations, cord.to)];
                const [x1, x2, bend] = [JACK, width - JACK, width * 0.42];
                return (
                  <path
                    key={`${cord.from} ${cord.to}`}
                    className={`cord ${cord.kind}${picked && !isPicked(cord) ? " dim" : ""}`}
                    d={`M${x1} ${y1} C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`}
                    strokeWidth={Math.max(2, (THICKEST * cord.requests) / most)}
                  >
                    <title>
                      {`${names.get(cord.from)} to ${names.get(cord.to)}: ${count(cord.requests)}`}
                    </title>
                  </path>
                );
              })}
            {callers.map((end) => (
              <Jack key={end.id} x={JACK} y={place(callers, end.id)} />
            ))}
            {destinations.map((end) => (
              <Jack key={end.id} x={width - JACK} y={place(destinations, end.id)} />
            ))}
          </svg>
        </div>
        {side(destinations, "destinations")}
      </div>
      <details>
        <summary>Show as a table</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Key</th>
                <th>Answered by</th>
                <th className="number">Requests</th>
              </tr>
            </thead>
            <tbody>
              {cords.map((cord) => (
                <tr key={`${cord.from} ${cord.to}`}>
                  <td>{names.get(cord.from)}</td>
                  <td>{names.get(cord.to)}</td>
                  <td className="number">{count(cord.requests)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}

export const JACK = 14; // half the width of a socket

export function Jack({ x, y }: { x: number; y: number }) {
  return (
    <g className="jack">
      <circle cx={x} cy={y} r={JACK - 1} />
      <circle cx={x} cy={y} r={5} />
    </g>
  );
}

export function Status({ provider }: { provider: Provider | undefined }) {
  if (!provider) return <span className="status">switched off</span>;
  const [className, sign, text] = {
    ok: ["good", "✓", "ready"],
    paused: ["critical", "!", `paused for ${Math.ceil(provider.paused_for_seconds)} s`],
    testing: ["warning", "?", "being tested"],
  }[provider.status] as [string, string, string];
  return (
    <span className="status">
      <span className={`sign ${className}`} aria-hidden="true">
        {sign}
      </span>
      {text}
    </span>
  );
}
