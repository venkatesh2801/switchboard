import { useEffect, useState } from "react";
import { loadReport, WrongToken, type Period, type Report } from "./api";
import { Overview } from "./Overview";
import { SignIn } from "./SignIn";

const PERIODS: [Period, string][] = [
  ["24h", "24 hours"],
  ["7d", "7 days"],
  ["30d", "30 days"],
  ["90d", "90 days"],
];
// Kept for this browser tab only, and gone when it closes.
const STORAGE = "switchboard-admin-token";

export function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem(STORAGE));
  const [refused, setRefused] = useState(false);
  const [period, setPeriod] = useState<Period>("7d");
  const [refreshes, setRefreshes] = useState(0);
  const [report, setReport] = useState<Report | null>(null);
  const [updated, setUpdated] = useState<Date | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!token) return;
    let current = true; // an older answer must not replace a newer one
    setLoading(true);
    loadReport(token, period)
      .then((loaded) => {
        if (!current) return;
        setReport(loaded);
        setUpdated(new Date());
        setProblem(null);
      })
      .catch((error: Error) => {
        if (!current) return;
        if (error instanceof WrongToken) signOut(true);
        else setProblem(error.message);
      })
      .finally(() => current && setLoading(false));
    return () => {
      current = false;
    };
  }, [token, period, refreshes]);

  function signIn(typed: string) {
    sessionStorage.setItem(STORAGE, typed);
    setRefused(false);
    setToken(typed);
  }

  function signOut(wasRefused: boolean) {
    sessionStorage.removeItem(STORAGE);
    setRefused(wasRefused);
    setToken(null);
    setReport(null);
    setUpdated(null);
    setProblem(null);
  }

  if (!token) return <SignIn refused={refused} onSignIn={signIn} />;

  return (
    <div className="page">
      <header className="top">
        <h1>Switchboard</h1>
        <button className="quiet" onClick={() => signOut(false)}>
          Sign out
        </button>
      </header>
      <div className="controls">
        <fieldset className="periods">
          <legend>Show the last</legend>
          {PERIODS.map(([value, label]) => (
            <label key={value}>
              <input
                type="radio"
                name="period"
                checked={period === value}
                onChange={() => setPeriod(value)}
              />
              {label}
            </label>
          ))}
        </fieldset>
        <button onClick={() => setRefreshes(refreshes + 1)} disabled={loading}>
          Refresh
        </button>
        <p className="note" role="status">
          {loading ? "Loading" : updated && `Updated at ${updated.toLocaleTimeString("en-GB")}`}
        </p>
      </div>
      {problem && (
        <p className="problem" role="alert">
          {problem}
        </p>
      )}
      {report && (
        <main className={loading ? "stale" : undefined}>
          <Overview report={report} />
        </main>
      )}
    </div>
  );
}
