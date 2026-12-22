import type { Metrics, Report } from "./api";
import { Connections } from "./Connections";
import { count, duration, money, moment, share } from "./format";
import { ErrorTable, KeyTable, ModelTable, ProviderTable } from "./Tables";
import { TimeChart } from "./TimeChart";

export function Overview({ report }: { report: Report }) {
  const { usage } = report;
  if (usage.totals.requests === 0) {
    return (
      <section className="empty">
        <h2>No requests in this time</h2>
        <p>
          Send one to <code>/v1/chat/completions</code> with an API key, then refresh. Or choose a
          longer time above.
        </p>
      </section>
    );
  }

  const steps = usage.over_time;
  const labels = steps.map((step) => moment(step.start, usage.step));
  return (
    <>
      <Numbers totals={usage.totals} />
      <Connections report={report} />
      <div className="charts">
        <TimeChart
          title={`Requests per ${usage.step}`}
          labels={labels}
          format={count}
          wholeNumbers
          series={[
            {
              name: "Answered by a provider",
              color: "provider",
              values: steps.map((step) => step.requests - step.cache_hits - step.errors),
            },
            {
              name: "From the cache",
              color: "cache",
              values: steps.map((step) => step.cache_hits),
            },
            { name: "Failed", color: "failed", values: steps.map((step) => step.errors) },
          ]}
        />
        <TimeChart
          title={`Cost per ${usage.step}`}
          labels={labels}
          format={money}
          series={[
            {
              name: "Cost",
              color: "provider",
              values: steps.map((step) => Number(step.cost_usd)),
            },
          ]}
        />
        <TimeChart
          title="Share of requests that failed"
          labels={labels}
          format={(value) => share(value, 1)}
          series={[
            {
              name: "Failed",
              color: "provider",
              values: steps.map((step) => (step.requests ? step.errors / step.requests : null)),
            },
          ]}
        />
        <TimeChart
          title="Time a provider needs for a reply"
          labels={labels}
          format={duration}
          lines
          series={[
            {
              name: "Half are faster than (p50)",
              color: "provider",
              values: steps.map((step) => step.latency_ms?.p50 ?? null),
            },
            {
              name: "95% are faster than (p95)",
              color: "second",
              values: steps.map((step) => step.latency_ms?.p95 ?? null),
            },
          ]}
        />
      </div>
      <KeyTable rows={usage.by_key} keys={report.keys} />
      <ModelTable rows={usage.by_model} />
      <ProviderTable rows={usage.by_provider} providers={report.providers} />
      <ErrorTable rows={usage.by_error} />
    </>
  );
}

function Numbers({ totals }: { totals: Metrics }) {
  const latency = totals.latency_ms;
  return (
    <dl className="numbers">
      <div>
        <dt>Requests</dt>
        <dd>{count(totals.requests)}</dd>
        <dd className="note">
          {count(totals.input_tokens)} tokens in, {count(totals.output_tokens)} out
        </dd>
      </div>
      <div>
        <dt>Cost</dt>
        <dd>{money(totals.cost_usd)}</dd>
        <dd className="note">{money(Number(totals.cost_usd) / totals.requests)} per request</dd>
      </div>
      <div>
        <dt>Failed</dt>
        <dd>{share(totals.errors, totals.requests)}</dd>
        <dd className="note">{count(totals.rescued)} saved by a backup</dd>
      </div>
      <div>
        <dt>Usual reply time</dt>
        <dd>{latency ? duration(latency.p50) : "No data"}</dd>
        <dd className="note">{latency && `95% within ${duration(latency.p95)}`}</dd>
      </div>
      <div>
        <dt>From the cache</dt>
        <dd>{share(totals.cache_hits, totals.requests)}</dd>
        <dd className="note">{count(totals.cache_hits)} free replies</dd>
      </div>
    </dl>
  );
}
