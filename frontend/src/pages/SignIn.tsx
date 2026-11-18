import { useQueryClient } from "@tanstack/react-query";
import { useState, type SubmitEvent } from "react";

import { ApiError, request } from "../api/client";
import { clearToken, setToken } from "../auth/token";
import type { Me } from "../api/types";

/** Development sign-in only. There is no production identity provider yet: in production
 * every request is refused with 401, and this screen says so instead of pretending. */
export function SignIn({ expired }: { expired?: boolean }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<ApiError | Error | null>(null);
  const [busy, setBusy] = useState(false);
  const client = useQueryClient();

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const token = value.trim().startsWith("Authorization:")
      ? value.trim().slice("Authorization:".length).trim()
      : value.trim();
    try {
      // Verify first with an explicit header: only a token the server accepts is stored,
      // so a bad one never mounts the workspace and this error stays on screen.
      await request<Me>("/api/v1/me", { headers: { Authorization: token } });
      setToken(token);
      await client.invalidateQueries();
    } catch (cause) {
      clearToken();
      setError(cause instanceof Error ? cause : new Error("Sign-in failed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page narrow signin">
      <h1>Memreda data workspace</h1>
      <p className="warn-text">
        <strong>Development sign-in.</strong> No production identity provider is connected yet, so
        a production deployment cannot sign anyone in. This form accepts a development token.
      </p>
      {expired ? <p role="alert">Your session ended. Paste a new token.</p> : null}
      <form onSubmit={(e) => void submit(e)}>
        <label htmlFor="token">Authorization header value</label>
        <textarea
          id="token"
          rows={4}
          value={value}
          placeholder="Dev eyJzdWIiOi…"
          onChange={(e) => {
            setValue(e.target.value);
          }}
          spellCheck={false}
          autoComplete="off"
        />
        <button type="submit" disabled={busy || value.trim() === ""}>
          {busy ? "Checking…" : "Sign in"}
        </button>
      </form>
      {error ? (
        <div className="panel panel-error" role="alert">
          <strong>Sign-in failed</strong>
          <p>{error instanceof ApiError ? `${error.message} (${error.code})` : error.message}</p>
          {error instanceof ApiError && error.detail ? <p>{error.detail}</p> : null}
        </div>
      ) : null}
      <details>
        <summary>How do I get a token?</summary>
        <p>From the repository, with the backend configured for development authentication:</p>
        <pre>
          {`cd backend
MEMREDA_DEV_AUTH_ENABLED=true uv run --env-file ../.env \\
  python -m memreda.devtoken --sub you@example.test \\
  --tenant <tenant-id> --role analyst`}
        </pre>
        <p>
          Create a tenant with <code>python -m memreda.admin create-tenant</code>, or a labelled
          demonstration tenant with <code>python -m memreda.admin seed-demo</code>.
        </p>
      </details>
    </div>
  );
}
