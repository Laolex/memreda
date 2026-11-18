import { useQueryClient } from "@tanstack/react-query";
import { useState, type SubmitEvent } from "react";

import { api } from "../api/client";
import { keys } from "../api/hooks";
import type { Store } from "../api/types";
import { ErrorPanel } from "../components/ui";

/** The smallest catalog write the workspace offers: a store is a prerequisite for any import. */
export function CreateStoreForm() {
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [timezone, setTimezone] = useState("Africa/Lagos");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const client = useQueryClient();

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post<Store>("/api/v1/stores", { code, name, timezone });
      await client.invalidateQueries({ queryKey: keys.stores });
    } catch (cause) {
      setError(cause);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="inline-form" onSubmit={(e) => void submit(e)}>
      <label>
        Store code
        <input value={code} onChange={(e) => { setCode(e.target.value); }} required maxLength={64} />
      </label>
      <label>
        Store name
        <input value={name} onChange={(e) => { setName(e.target.value); }} required maxLength={200} />
      </label>
      <label>
        Timezone (IANA)
        <input value={timezone} onChange={(e) => { setTimezone(e.target.value); }} required />
      </label>
      <button type="submit" disabled={busy}>
        {busy ? "Creating…" : "Create store"}
      </button>
      {error ? <ErrorPanel error={error} /> : null}
    </form>
  );
}
