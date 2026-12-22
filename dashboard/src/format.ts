const whole = new Intl.NumberFormat("en");
const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });

export function count(value: number): string {
  return value < 10_000 ? whole.format(value) : compact.format(value);
}

/** One request often costs far less than a cent, so small amounts keep two useful digits. */
export function money(value: number | string): string {
  const amount = Number(value);
  const digits = amount > 0 && amount < 1 ? 1 - Math.floor(Math.log10(amount)) : 2;
  return `$${amount.toLocaleString("en", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function duration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

/** 0% and 100% are exact. A very small share is never rounded away to nothing. */
export function share(part: number, total: number): string {
  if (total === 0) return "0%";
  const percent = (100 * part) / total;
  if (part > 0 && percent < 0.1) return "under 0.1%";
  if (part < total && percent > 99.9) return "over 99.9%";
  return percent % 1 === 0 || percent >= 10 ? `${Math.round(percent)}%` : `${percent.toFixed(1)}%`;
}

export function moment(start: string, step: "hour" | "day"): string {
  const date = new Date(start);
  return step === "hour"
    ? date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
    : date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

/** Round numbers from 0 to just above the highest value, for the side of a chart. */
export function ticks(highest: number, onlyWhole = false): number[] {
  if (highest <= 0) return [0, 1];
  const rough = highest / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const nice = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough * 0.999)!;
  const size = onlyWhole ? Math.max(1, Math.ceil(nice)) : nice;
  const steps = Math.ceil(highest / size - 1e-9);
  return Array.from({ length: steps + 1 }, (_, i) => Number((i * size).toPrecision(12)));
}
