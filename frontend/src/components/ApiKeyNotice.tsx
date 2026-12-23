import { useState } from "react";
import type { FormEvent } from "react";

export function ApiKeyNotice({
  rejected,
  onSubmit,
}: {
  rejected: boolean;
  onSubmit: (key: string) => void;
}) {
  const [draft, setDraft] = useState("");

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const key = draft.trim();
    if (!key) return;
    setDraft("");
    onSubmit(key);
  };

  return (
    <section className="notice" role="alert">
      <div>
        <strong>API key required</strong>
        <p>
          {rejected ? "The saved key was rejected. " : ""}Enter the API key configured on the
          server. It is kept only for this browser tab.
        </p>
      </div>
      <form className="api-key-form" onSubmit={submit}>
        <input
          type="password"
          aria-label="API key"
          autoComplete="off"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="X-API-Key"
        />
        <button type="submit" disabled={!draft.trim()}>
          Use key
        </button>
      </form>
    </section>
  );
}
