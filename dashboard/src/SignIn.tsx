import type { FormEvent } from "react";

export function SignIn(props: { refused: boolean; onSignIn: (token: string) => void }) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = String(new FormData(event.currentTarget).get("token")).trim();
    if (token) props.onSignIn(token);
  }

  return (
    <main className="sign-in">
      <img src="/dashboard/icon.svg" alt="" width="48" height="48" />
      <h1>Switchboard</h1>
      <form onSubmit={submit}>
        <label htmlFor="token">Admin token</label>
        <input
          id="token"
          name="token"
          type="password"
          autoComplete="current-password"
          autoFocus
          required
          aria-describedby="hint"
        />
        <p id="hint" className="note">
          The value of ADMIN_TOKEN in the gateway's settings, such as its .env file.
        </p>
        {props.refused && (
          <p className="problem" role="alert">
            The gateway did not accept that token. Copy it again and check for missing characters.
          </p>
        )}
        <button className="main">Open dashboard</button>
      </form>
    </main>
  );
}
