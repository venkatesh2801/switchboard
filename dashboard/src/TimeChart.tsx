import { useState, type KeyboardEvent, type PointerEvent } from "react";
import { ticks } from "./format";
import { useWidth } from "./useWidth";

export interface Series {
  name: string;
  color: "provider" | "cache" | "failed" | "second";
  /** One value per step. Null means there is nothing to show, which is not zero. */
  values: (number | null)[];
}

interface Props {
  title: string;
  labels: string[];
  series: Series[];
  format: (value: number) => string;
  lines?: boolean; // columns otherwise, stacked if there are several series
  wholeNumbers?: boolean;
}

const PLOT = 150;
const TOP = 10;
const BOTTOM = 26;
const LEFT = 58;
const RIGHT = 8;

export function TimeChart({ title, labels, series, format, lines, wholeNumbers }: Props) {
  const [space, width] = useWidth();
  const [active, setActive] = useState<number | null>(null);

  const highest = lines
    ? Math.max(...series.flatMap((line) => line.values.map((value) => value ?? 0)))
    : Math.max(...labels.map((_, i) => total(series, i)));
  const scale = ticks(highest, wholeNumbers);
  const slot = (width - LEFT - RIGHT) / labels.length;
  const x = (i: number) => LEFT + (i + 0.5) * slot;
  const y = (value: number) => TOP + PLOT * (1 - value / scale.at(-1)!);
  const every = Math.ceil(labels.length / Math.max(2, Math.floor((width - LEFT) / 72)));

  function point(event: PointerEvent<SVGSVGElement>) {
    const across = event.clientX - event.currentTarget.getBoundingClientRect().left - LEFT;
    setActive(Math.min(labels.length - 1, Math.max(0, Math.floor(across / slot))));
  }

  function step(event: KeyboardEvent) {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!move) return;
    event.preventDefault();
    setActive(Math.min(labels.length - 1, Math.max(0, (active ?? labels.length - 1) + move)));
  }

  return (
    <section className="chart">
      <h2>{title}</h2>
      {series.length > 1 && (
        <ul className="legend">
          {series.map(({ name, color }) => (
            <li key={name}>
              <span className={`${lines ? "line-key" : "box-key"} ${color}`} />
              {name}
            </li>
          ))}
        </ul>
      )}
      <div className="plot" ref={space}>
        <svg
          width={width}
          height={TOP + PLOT + BOTTOM}
          role="img"
          aria-label={`${title}. Use the left and right arrow keys, or the table below.`}
          tabIndex={0}
          onPointerMove={point}
          onPointerDown={point}
          onPointerLeave={() => setActive(null)}
          onFocus={() => setActive(active ?? labels.length - 1)}
          onBlur={() => setActive(null)}
          onKeyDown={step}
        >
          {scale.map((value) => (
            <g key={value}>
              <line
                className={value === 0 ? "axis" : "grid"}
                x1={LEFT}
                x2={width - RIGHT}
                y1={y(value)}
                y2={y(value)}
              />
              <text x={LEFT - 8} y={y(value)} dy="0.32em" textAnchor="end">
                {format(value)}
              </text>
            </g>
          ))}
          {labels.map(
            (label, i) =>
              (labels.length - 1 - i) % every === 0 && (
                <text key={label + i} x={x(i)} y={TOP + PLOT + 18} textAnchor="middle">
                  {label}
                </text>
              ),
          )}
          {active !== null && (
            <line className="crosshair" x1={x(active)} x2={x(active)} y1={TOP} y2={TOP + PLOT} />
          )}
          {lines
            ? series.map((line) => <Line key={line.name} line={line} x={x} y={y} active={active} />)
            : labels.map((_, i) => (
                <Column key={i} series={series} i={i} x={x(i)} y={y} slot={slot} />
              ))}
        </svg>
        {active !== null && (
          <div
            className="tooltip"
            style={x(active) > width / 2 ? { right: width - x(active) + 12 } : { left: x(active) + 12 }}
          >
            <p>{labels[active]}</p>
            {series.map(({ name, color, values }) => (
              <p key={name}>
                {series.length > 1 && <span className={`line-key ${color}`} />}
                <strong>{show(values[active])}</strong> {series.length > 1 && name}
              </p>
            ))}
          </div>
        )}
      </div>
      <details>
        <summary>Show as a table</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                {series.map(({ name }) => (
                  <th key={name} className="number">
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {labels.map((label, i) => (
                <tr key={label + i}>
                  <td>{label}</td>
                  {series.map(({ name, values }) => (
                    <td key={name} className="number">
                      {show(values[i])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );

  function show(value: number | null | undefined) {
    return value == null ? "no data" : format(value);
  }
}

function total(series: Series[], i: number): number {
  return series.reduce((sum, { values }) => sum + (values[i] ?? 0), 0);
}

/** The parts of one step on top of each other. Only the highest one has round corners. */
function Column(props: {
  series: Series[];
  i: number;
  x: number;
  y: (value: number) => number;
  slot: number;
}) {
  const { series, i, x, y, slot } = props;
  const width = Math.max(1, Math.min(24, slot - 2));
  const parts = series.filter(({ values }) => values[i]);
  let sum = 0;
  return parts.map(({ name, color, values }, n) => {
    const bottom = y(sum) - (n > 0 ? 2 : 0);
    sum += values[i]!;
    const top = Math.min(y(sum), bottom - 1);
    const round = n === parts.length - 1 ? Math.min(4, width / 2, bottom - top) : 0;
    const left = x - width / 2;
    return (
      <path
        key={name}
        className={`mark ${color}`}
        d={
          `M${left} ${bottom} V${top + round} q0 ${-round} ${round} ${-round}` +
          ` h${width - 2 * round} q${round} 0 ${round} ${round} V${bottom} Z`
        }
      />
    );
  });
}

/** A line with gaps where there is no data. A value with no neighbours becomes a dot. */
function Line(props: {
  line: Series;
  x: (i: number) => number;
  y: (value: number) => number;
  active: number | null;
}) {
  const { line, x, y, active } = props;
  const { values, color } = line;
  const has = (i: number) => values[i] != null;
  const path = values
    .map((value, i) => (value == null ? "" : `${has(i - 1) ? "L" : "M"}${x(i)} ${y(value)}`))
    .join(" ");
  return (
    <g className={`line ${color}`}>
      <path d={path} />
      {values.map(
        (value, i) =>
          value != null &&
          (i === active || (!has(i - 1) && !has(i + 1))) && (
            <circle key={i} cx={x(i)} cy={y(value)} r={4} />
          ),
      )}
    </g>
  );
}
