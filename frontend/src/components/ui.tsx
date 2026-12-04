import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { ApiError } from "../api/client";

// ---------------------------------------------------------------- request states

export function ErrorPanel({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const api = error instanceof ApiError ? error : null;
  return (
    <div className="panel panel-error" role="alert">
      <strong>{api ? api.message : "Something went wrong"}</strong>
      {api?.detail ? <p>{api.detail}</p> : null}
      {!api ? <p>{error instanceof Error ? error.message : "Unknown error"}</p> : null}
      {api ? (
        <p className="muted">
          Error code <code>{api.code}</code>
          {api.status > 0 ? <> (HTTP {api.status})</> : null}
          {api.correlationId ? (
            <>
              {" "}
              · reference <code>{api.correlationId}</code>
            </>
          ) : null}
        </p>
      ) : null}
      {api?.retryable && onRetry ? (
        <button type="button" onClick={onRetry}>
          Try again
        </button>
      ) : null}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="loading" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" /> {label}…
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      {children ? <p>{children}</p> : null}
    </div>
  );
}

/** Loading, error, empty and loaded states for one query. Stale data stays visible during a
 * background refetch and a failed refetch is shown next to it, never silently swallowed. */
export function QueryState<T>({
  query,
  label,
  isEmpty,
  empty,
  children,
}: {
  query: UseQueryResult<T>;
  label?: string;
  isEmpty?: (data: T) => boolean;
  empty?: ReactNode;
  children: (data: T) => ReactNode;
}) {
  if (query.isPending) return <Loading {...(label ? { label } : {})} />;
  if (query.isError && query.data === undefined) {
    return (
      <ErrorPanel
        error={query.error}
        onRetry={() => {
          void query.refetch();
        }}
      />
    );
  }
  if (query.data === undefined) return <Loading />;
  return (
    <>
      {query.isError ? (
        <ErrorPanel
          error={query.error}
          onRetry={() => {
            void query.refetch();
          }}
        />
      ) : null}
      {isEmpty?.(query.data) ? empty : children(query.data)}
    </>
  );
}

// ---------------------------------------------------------------- badges

export function Badge({
  tone,
  children,
  title,
}: {
  tone: "neutral" | "good" | "warn" | "bad" | "info" | "demo";
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`badge badge-${tone}`} {...(title ? { title } : {})}>
      {children}
    </span>
  );
}

const STATE_TONE: Record<string, "neutral" | "good" | "warn" | "bad" | "info"> = {
  uploaded: "neutral",
  validated: "info",
  committed: "good",
  retracted: "warn",
  rejected: "neutral",
  failed: "bad",
};

const STATE_LABEL: Record<string, string> = {
  uploaded: "Uploaded, not validated",
  validated: "Validated, awaiting decision",
  committed: "Committed",
  retracted: "Withdrawn (retracted)",
  rejected: "Rejected, not committed",
  failed: "Failed validation",
};

export function StateBadge({ state }: { state: string }) {
  return <Badge tone={STATE_TONE[state] ?? "neutral"}>{STATE_LABEL[state] ?? state}</Badge>;
}

/** Where a batch came from. `seed` batches are synthetic demonstration data. */
export function OriginBadge({ origin }: { origin: string }) {
  return origin === "seed" ? (
    <Badge tone="demo" title="Created by the demonstration seeder. Synthetic data.">
      Demo (seeded)
    </Badge>
  ) : (
    <Badge tone="neutral" title="A person uploaded this file.">
      Uploaded
    </Badge>
  );
}

const PROVENANCE: Record<string, string> = {
  observed: "Taken directly from a source row.",
  derived: "Computed exactly from observed rows (for example a sum of receipt lines).",
  estimated: "Produced by a model. An estimate of demand, never a recorded sale.",
};

/** Every quantity is labelled observed, derived or estimated (product rule). */
export function ProvenanceBadge({ kind }: { kind: string | null | undefined }) {
  if (!kind) return <Badge tone="neutral">no value</Badge>;
  return (
    <Badge tone={kind === "estimated" ? "warn" : "neutral"} title={PROVENANCE[kind] ?? kind}>
      {kind}
    </Badge>
  );
}

// ---------------------------------------------------------------- the missing-is-not-zero cell

/** The only place a daily quantity is rendered. A missing day shows "unknown", never 0. */
export function QuantityCell({
  status,
  quantity,
}: {
  status: string;
  quantity: string | null | undefined;
}) {
  if (status === "missing" || quantity === null || quantity === undefined) {
    return (
      <span className="qty qty-missing" title="No data for this day. This is unknown, not zero.">
        unknown
      </span>
    );
  }
  if (status === "observed_zero") {
    return (
      <span
        className="qty qty-zero"
        title="Zero, because the file claimed to report every sale on this day."
      >
        0 <small>(true zero)</small>
      </span>
    );
  }
  return <span className="qty">{quantity}</span>;
}

export function DemoNotice({ children }: { children?: ReactNode }) {
  return (
    <p className="demo-note">
      <Badge tone="demo">Demonstration data</Badge> {children ?? "Synthetic. Not a real retailer."}
    </p>
  );
}

export function Hash({ value }: { value: string }) {
  return (
    <code className="hash" title={value}>
      {value}
    </code>
  );
}

export function SectionTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="section-title">
      <h2>{children}</h2>
      {aside}
    </div>
  );
}

// ---------------------------------------------------------------- page structure
/** The header of every workspace page: workspace label, title, one-line purpose, actions. */
export function PageHeader({
  eyebrow,
  title,
  lede,
  actions,
}: {
  eyebrow: string;
  title: string;
  lede?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div>
        <div className="eyebrow">{eyebrow}</div>
        <h1>{title}</h1>
        {lede ? <p className="lede">{lede}</p> : null}
      </div>
      {actions ? <div className="actions">{actions}</div> : null}
    </header>
  );
}

/** One headline number with its label. ``value`` is shown as given; callers pass real counts. */
export function StatTile({
  label,
  value,
  unit,
  note,
  tone,
}: {
  label: string;
  value: ReactNode;
  unit?: string;
  note?: ReactNode;
  tone?: "good" | "warn" | "bad";
}) {
  return (
    <div className={`tile${tone ? ` tile-${tone}` : ""}`}>
      <span className="tile-label">{label}</span>
      <span className="tile-value">
        {value}
        {unit ? <small> {unit}</small> : null}
      </span>
      {note ? <span className="tile-note">{note}</span> : null}
    </div>
  );
}

/** Horizontal scrolling for wide tables on small screens. */
export function TableWrap({ children }: { children: ReactNode }) {
  return <div className="table-wrap">{children}</div>;
}

/** Shown when there is data but not enough of it to support a number. */
export function InsufficientEvidence({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="insufficient" role="note">
      <strong>{title}</strong>
      {children ? <span className="muted">{children}</span> : null}
    </div>
  );
}
