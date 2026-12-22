import type { ReactNode } from "react";
import type { ErrorCount, Key, KeyUsage, Latency, ModelUsage, Provider, ProviderUsage } from "./api";
import { Status } from "./Connections";
import { count, duration, money, share } from "./format";

export function KeyTable({ rows, keys }: { rows: KeyUsage[]; keys: Key[] }) {
  const most = Math.max(...rows.map((row) => row.requests));
  return (
    <Table
      title="API keys"
      columns={["Key", "Requests", "Failed", "Cache", "Cost", "p50", "p95", "Budget this month"]}
    >
      {rows.map((row) => (
        <tr key={row.key_id}>
          <th scope="row">{row.name ?? "No valid key"}</th>
          <Bar value={row.requests} most={most} />
          <td className="number">{share(row.errors, row.requests)}</td>
          <td className="number">{share(row.cache_hits, row.requests)}</td>
          <td className="number">{money(row.cost_usd)}</td>
          <Speed latency={row.latency_ms} />
          <Budget owner={keys.find((key) => key.id === row.key_id)} />
        </tr>
      ))}
    </Table>
  );
}

export function ModelTable({ rows }: { rows: ModelUsage[] }) {
  const most = Math.max(...rows.map((row) => row.requests));
  return (
    <Table
      title="Models"
      columns={["Model", "Requests", "Failed", "Cache", "Cost", "p50", "p95", "Tokens out"]}
    >
      {rows.map((row) => (
        <tr key={row.model}>
          <th scope="row">{row.model ?? "Refused before the model was read"}</th>
          <Bar value={row.requests} most={most} />
          <td className="number">{share(row.errors, row.requests)}</td>
          <td className="number">{share(row.cache_hits, row.requests)}</td>
          <td className="number">{money(row.cost_usd)}</td>
          <Speed latency={row.latency_ms} />
          <td className="number">{count(row.output_tokens)}</td>
        </tr>
      ))}
    </Table>
  );
}

export function ProviderTable(props: { rows: ProviderUsage[]; providers: Provider[] }) {
  const most = Math.max(...props.rows.map((row) => row.calls));
  return (
    <Table
      title="Providers"
      note="Counts every call, so also the failed ones that a retry or a backup model made good."
      columns={["Provider", "Calls", "Failed", "Cost", "p50", "p95", "Now"]}
    >
      {props.rows.map((row) => (
        <tr key={row.provider}>
          <th scope="row">{row.provider}</th>
          <Bar value={row.calls} most={most} />
          <td className="number">{share(row.failed_calls, row.calls)}</td>
          <td className="number">{money(row.cost_usd)}</td>
          <Speed latency={row.latency_ms} />
          <td className="text">
            <Status provider={props.providers.find(({ name }) => name === row.provider)} />
          </td>
        </tr>
      ))}
    </Table>
  );
}

export function ErrorTable({ rows }: { rows: ErrorCount[] }) {
  if (rows.length === 0) return null;
  const most = Math.max(...rows.map((row) => row.requests));
  return (
    <Table
      title="Why requests failed"
      note="client_disconnected means the app stopped waiting. It does not count as failed above."
      columns={["Error code", "Requests"]}
      narrow
    >
      {rows.map((row) => (
        <tr key={row.code}>
          <th scope="row">{row.code}</th>
          <Bar value={row.requests} most={most} />
        </tr>
      ))}
    </Table>
  );
}

const TEXT_COLUMNS = ["Requests", "Calls", "Budget this month", "Now"];

interface TableProps {
  title: string;
  note?: string;
  columns: string[];
  narrow?: boolean;
  children: ReactNode;
}

function Table(props: TableProps) {
  return (
    <section className={props.narrow ? "narrow" : undefined}>
      <h2>{props.title}</h2>
      {props.note && <p className="note">{props.note}</p>}
      <div className="scroll">
        <table>
          <thead>
            <tr>
              {props.columns.map((column, i) => (
                <th key={column} className={i === 0 ? "" : TEXT_COLUMNS.includes(column) ? "text" : "number"}>
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>{props.children}</tbody>
        </table>
      </div>
    </section>
  );
}

function Bar({ value, most }: { value: number; most: number }) {
  return (
    <td className="text bar">
      <span style={{ width: `${(70 * value) / most}%` }} />
      {count(value)}
    </td>
  );
}

function Speed({ latency }: { latency: Latency | null }) {
  return [latency?.p50, latency?.p95].map((value, i) => (
    <td key={i} className="number">
      {value == null ? "no data" : duration(value)}
    </td>
  ));
}

function Budget({ owner }: { owner: Key | undefined }) {
  if (!owner?.budget_usd) return <td className="text note">{owner ? "no limit" : ""}</td>;
  const [spent, budget] = [Number(owner.spent_usd), Number(owner.budget_usd)];
  const used = budget > 0 ? Math.min(1, spent / budget) : 1;
  return (
    <td className="text">
      <span className="meter">
        <span style={{ width: `${100 * used}%` }} />
      </span>
      {money(spent)} of {money(budget)}
      {used === 1 && ", used up"}
    </td>
  );
}
