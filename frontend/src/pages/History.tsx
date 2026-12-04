import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { RunList } from "./Runs";

import { useBatch, useBatchesInfinite, useDataQuality, useMe } from "../api/hooks";
import type { BatchDetail, BatchEvent, DataQuality } from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import {
  Badge,
  DemoNotice,
  Empty,
  ErrorPanel,
  Hash,
  Loading,
  OriginBadge,
  PageHeader,
  QueryState,
  SectionTitle,
  StateBadge,
} from "../components/ui";
import { formatBytes, formatInstant, localInputToUtcIso, shiftMicros, shortHash } from "../lib/format";
import { readProfile } from "../lib/profile";

const COMPARE_ROWS: readonly (readonly [string, (q: DataQuality) => number])[] = [
  ["Observed days", (q) => q.totals.observed_days],
  ["True-zero days", (q) => q.totals.observed_zero_days],
  ["Unknown (missing) days", (q) => q.totals.missing_days],
  ["Committed batches", (q) => q.batches.length],
];

const STATES = ["", "committed", "retracted", "validated", "uploaded", "rejected", "failed"] as const;

export function HistoryPage() {
  const { batchId } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "imports" ? "imports" : "runs";
  const me = useMe();
  if (batchId) {
    return (
      <div className="stack">
        <PageHeader eyebrow="Evidence & History" title="Evidence" />
        {me.data?.data_origin === "demonstration" ? <DemoNotice /> : null}
        <BatchHistory id={batchId} />
      </div>
    );
  }
  return (
    <div className="stack">
      <PageHeader
        eyebrow="Evidence & History"
        title="Evidence"
        lede="Stored forecast runs with their hashes and model chains, and every import with its original file. Each step links to the one before it."
      />
      <ol className="chain" aria-label="Evidence chain">
        <li>Source file · SHA-256</li>
        <li>Import batch · mapping profile version</li>
        <li>Raw rows · row issues</li>
        <li>Observations · as known at</li>
        <li>Forecast run · input and output hashes</li>
      </ol>
      {me.data?.data_origin === "demonstration" ? <DemoNotice /> : null}
      <div className="tabs" role="tablist" aria-label="Evidence">
        {(
          [
            ["runs", "Forecast runs"],
            ["imports", "Import batches"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            className={`tab${tab === key ? " active" : ""}`}
            onClick={() => {
              setParams(key === "runs" ? {} : { tab: key });
            }}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "runs" ? <RunList /> : <BatchList />}
    </div>
  );
}

// ---------------------------------------------------------------- list

function BatchList() {
  const { store } = useStoreSelection();
  const [allStores, setAllStores] = useState(false);
  const [state, setState] = useState<string>("");
  const query = useBatchesInfinite(allStores ? "" : (store?.id ?? ""), state ? [state] : []);
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section className="card stack">
      <div className="filters">
        <label>
          Status
          <select
            value={state}
            onChange={(e) => {
              setState(e.target.value);
            }}
          >
            {STATES.map((s) => (
              <option key={s} value={s}>
                {s === "" ? "All" : s}
              </option>
            ))}
          </select>
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={allStores}
            onChange={(e) => {
              setAllStores(e.target.checked);
            }}
          />
          All stores
        </label>
      </div>
      {!allStores && !store ? (
        <Empty title="No store selected" />
      ) : query.isPending ? (
        <Loading label="Loading history" />
      ) : query.isError && items.length === 0 ? (
        <ErrorPanel
          error={query.error}
          onRetry={() => {
            void query.refetch();
          }}
        />
      ) : items.length === 0 ? (
        <Empty title={state ? `No ${state} batches` : "Nothing has been imported yet"}>
          <Link to="/import">Import a file</Link>
        </Empty>
      ) : (
        <>
          <table>
            <thead>
              <tr>
                <th>File</th>
                <th>Source</th>
                <th>Status</th>
                <th>Source file identity (SHA-256)</th>
                <th>Profile</th>
                <th className="num">Run</th>
                <th className="num">Accepted / rejected</th>
                <th>Created</th>
                <th>Committed</th>
              </tr>
            </thead>
            <tbody>
              {items.map((b) => (
                <tr key={b.id}>
                  <td>
                    <Link to={`/history/${b.id}`}>{b.original_filename ?? "(unnamed)"}</Link>
                    <div className="muted">{b.dataset_kind}</div>
                  </td>
                  <td>
                    <OriginBadge origin={b.origin} />
                  </td>
                  <td>
                    <StateBadge state={b.state} />
                  </td>
                  <td>
                    <code title={b.source_file.content_sha256}>{shortHash(b.source_file.content_sha256)}</code>
                    <div className="muted">{formatBytes(b.source_file.byte_size)}</div>
                  </td>
                  <td>
                    {b.profile.name} v{b.profile.version}
                  </td>
                  <td className="num">{b.latest_run}</td>
                  <td className="num">
                    {b.latest_validation
                      ? `${String(b.latest_validation.rows_accepted)} / ${String(b.latest_validation.rows_rejected)}`
                      : "—"}
                  </td>
                  <td>{formatInstant(b.created_at)}</td>
                  <td>{formatInstant(b.committed_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {query.hasNextPage ? (
            <button
              type="button"
              disabled={query.isFetchingNextPage}
              onClick={() => {
                void query.fetchNextPage();
              }}
            >
              {query.isFetchingNextPage ? "Loading…" : "Load older batches"}
            </button>
          ) : (
            <p className="muted">That is every batch.</p>
          )}
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- one batch

const EVENT_LABEL: Record<string, string> = {
  uploaded: "File uploaded and stored",
  validated: "Validation run",
  validation_failed: "Validation failed (file unusable)",
  committed: "Committed",
  retracted: "Withdrawn (retracted)",
  rejected: "Rejected, never committed",
};

function eventSummary(e: BatchEvent): string {
  const d = e.detail;
  if (e.type === "validated" || e.type === "validation_failed") {
    return `run ${String(d.run_number)}: ${String(d.rows_accepted)} accepted, ${String(d.rows_rejected)} rejected of ${String(d.rows_total)} rows`;
  }
  if (e.type === "retracted") return `reason: “${String(d.reason)}”`;
  if (e.type === "uploaded") {
    return `${d.origin === "seed" ? "created by the demo seeder" : "uploaded by a person"}${typeof d.original_filename === "string" ? `, named ${d.original_filename}` : ""}`;
  }
  if (e.type === "rejected") return "the person who rejected it was not recorded";
  return "";
}

function BatchHistory({ id }: { id: string }) {
  const batch = useBatch(id);
  return (
    <QueryState query={batch} label="Loading batch">
      {(b) => <BatchDetailView b={b} />}
    </QueryState>
  );
}

function BatchDetailView({ b }: { b: BatchDetail }) {
  const [asOf, setAsOf] = useState<string>("");
  return (
    <>
      <p>
        <Link to="/history?tab=imports">← All imports</Link>
      </p>
      <section className="card stack">
        <SectionTitle>
          {b.original_filename ?? "(unnamed file)"} <OriginBadge origin={b.origin} /> <StateBadge state={b.state} />
        </SectionTitle>
        <dl className="facts">
          <dt>Source file identity</dt>
          <dd>
            <Hash value={b.source_file.content_sha256} />
            <div className="muted">
              SHA-256 of the stored bytes ({formatBytes(b.source_file.byte_size)}). The same bytes
              always have the same identity; the stored copy is re-checked against it before every
              use.
            </div>
          </dd>
          <dt>Mapping profile</dt>
          <dd>
            {b.profile.name} version {b.profile.version}{" "}
            <span className="muted">
              (<code title={b.profile.spec_sha256}>{shortHash(b.profile.spec_sha256)}</code>)
            </span>
          </dd>
          <dt>Kind and store</dt>
          <dd>{b.dataset_kind}</dd>
          <dt>Batch id</dt>
          <dd>
            <code>{b.id}</code>
          </dd>
          {b.failure_code ? (
            <>
              <dt>Failure</dt>
              <dd className="bad-text">
                <code>{b.failure_code}</code>
              </dd>
            </>
          ) : null}
        </dl>
        {b.state === "validated" || b.state === "uploaded" ? (
          <p>
            <Link to={`/import/${b.id}`}>Continue this import</Link>
          </p>
        ) : null}
      </section>

      <section className="card stack" aria-labelledby="runs">
        <SectionTitle>
          <span id="runs">Ingestion runs</span>
        </SectionTitle>
        {b.runs.length === 0 ? (
          <Empty title="Never validated" />
        ) : (
          <table>
            <thead>
              <tr>
                <th className="num">Run</th>
                <th>Outcome</th>
                <th className="num">Rows</th>
                <th className="num">Accepted</th>
                <th className="num">Rejected</th>
                <th>Result hash</th>
                <th>When and who</th>
              </tr>
            </thead>
            <tbody>
              {b.runs.map((r) => (
                <tr key={r.run_number}>
                  <td className="num">{r.run_number}</td>
                  <td>{r.outcome}</td>
                  <td className="num">{r.rows_total}</td>
                  <td className="num">{r.rows_accepted}</td>
                  <td className="num">{r.rows_rejected}</td>
                  <td>{r.result_sha256 ? <code title={r.result_sha256}>{shortHash(r.result_sha256)}</code> : "—"}</td>
                  <td>
                    {formatInstant(r.created_at)} · {r.created_by ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card stack" aria-labelledby="events">
        <SectionTitle>
          <span id="events">Commit and withdrawal events</span>
        </SectionTitle>
        <ol className="timeline">
          {b.events.map((e, i) => (
            <li key={`${e.type}-${String(i)}`}>
              <div>
                <strong>{EVENT_LABEL[e.type] ?? e.type}</strong>{" "}
                <span className="muted">
                  {formatInstant(e.at)} · {e.by ?? "actor not recorded"}
                </span>
              </div>
              <div className="muted">{eventSummary(e)}</div>
              {e.type === "committed" || e.type === "retracted" ? (
                <div className="event-actions">
                  <button
                    type="button"
                    className="link"
                    onClick={() => {
                      setAsOf(shiftMicros(e.at, -1));
                    }}
                  >
                    Inspect data just before this
                  </button>
                  {" · "}
                  <button
                    type="button"
                    className="link"
                    onClick={() => {
                      setAsOf(e.at);
                    }}
                  >
                    Inspect data as of this moment
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ol>
      </section>

      {b.state === "committed" || b.state === "retracted" ? (
        <HistoricalInspector batch={b} asOf={asOf} setAsOf={setAsOf} />
      ) : null}
    </>
  );
}

// ---------------------------------------------------------------- as_of inspection

function HistoricalInspector({
  batch,
  asOf,
  setAsOf,
}: {
  batch: BatchDetail;
  asOf: string;
  setAsOf: (value: string) => void;
}) {
  const [manual, setManual] = useState("");
  const profile = readProfile(batch.latest_validation?.quality_profile);
  // Both views use this batch's date window, so the comparison is like for like.
  const from = profile?.businessDateMin ?? "";
  const to = profile?.businessDateMax ?? "";
  const then = useDataQuality(batch.store_id, from, to, asOf);
  const now = useDataQuality(batch.store_id, from, to, "");

  return (
    <section className="card stack" aria-labelledby="asof">
      <SectionTitle>
        <span id="asof">Historical inspection</span>
      </SectionTitle>
      <p className="muted">
        What was known at an earlier moment, next to what is known now. Committing or withdrawing
        a batch never changes what an earlier moment showed.
      </p>
      <div className="inline-form">
        <label>
          Known as of (UTC)
          <input
            type="datetime-local"
            step={1}
            value={manual}
            onChange={(e) => {
              setManual(e.target.value);
              const iso = localInputToUtcIso(e.target.value);
              if (iso) setAsOf(iso);
            }}
          />
        </label>
        {asOf ? (
          <button
            type="button"
            className="secondary"
            onClick={() => {
              setAsOf("");
              setManual("");
            }}
          >
            Clear
          </button>
        ) : null}
      </div>
      {!asOf ? (
        <Empty title="Choose a moment">
          Use the links in the event list above, or enter a time. Times are UTC.
        </Empty>
      ) : (
        <>
          <p>
            Comparing <strong>{formatInstant(asOf)}</strong> with <strong>now</strong>
            {from && to ? ` for ${from} to ${to}` : ""}.{" "}
            <Link to={`/quality?as_of=${encodeURIComponent(asOf)}`}>Open the full data-quality view as of then</Link>
          </p>
          {then.isError ? (
            <ErrorPanel
              error={then.error}
              onRetry={() => {
                void then.refetch();
              }}
            />
          ) : then.isPending || now.isPending ? (
            <Loading label="Comparing" />
          ) : now.isError ? (
            <ErrorPanel error={now.error} />
          ) : (
            <table aria-label="Then versus now">
              <thead>
                <tr>
                  <th />
                  <th className="num">As known then</th>
                  <th className="num">Known now</th>
                </tr>
              </thead>
              <tbody>
                {COMPARE_ROWS.map(([label, pick]) => (
                  <tr key={label}>
                    <td>{label}</td>
                    <td className="num">{pick(then.data)}</td>
                    <td className="num">{pick(now.data)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {then.data?.batches.some((x) => x.batch_id === batch.id) ? (
            <Badge tone="good">This batch is part of what was known then</Badge>
          ) : then.data ? (
            <Badge tone="warn">This batch was not part of what was known then</Badge>
          ) : null}
        </>
      )}
    </section>
  );
}
