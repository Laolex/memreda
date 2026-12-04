import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useProducts, useRun, useRuns, useStoredSeries, useVerifyRun } from "../api/hooks";
import type { Product, RunHeader, StoredSeriesSummary, VerifyResult } from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import {
  Badge,
  Empty,
  ErrorPanel,
  Hash,
  Loading,
  PageHeader,
  ProvenanceBadge,
  QueryState,
  SectionTitle,
  TableWrap,
} from "../components/ui";
import { INTERVALS } from "../lib/forecast";
import { formatInstant, shortHash } from "../lib/format";

const STATUS_TONE: Record<string, "good" | "warn" | "neutral"> = {
  completed: "good",
  completed_with_failures: "warn",
};

export function RunStatus({ status }: { status: string }) {
  return (
    <Badge tone={STATUS_TONE[status] ?? "neutral"}>
      {status === "completed_with_failures" ? "completed, some not forecast" : status}
    </Badge>
  );
}

/** Stored forecast runs of the selected store, newest first. */
export function RunList() {
  const { store } = useStoreSelection();
  const runs = useRuns(store?.id ?? "");
  if (!store) return <Empty title="No store selected">Select a store to see its forecast runs.</Empty>;
  return (
    <QueryState
      query={runs}
      label="Loading forecast runs"
      isEmpty={(p) => p.items.length === 0}
      empty={
        <Empty title="No stored forecast runs for this store">
          In <Link to="/oracle">ORACLE</Link>, compute a forecast and choose{" "}
          <strong>Save as forecast run</strong>. Stored runs are immutable and can be verified.
        </Empty>
      }
    >
      {(page) => <RunTable runs={page.items} />}
    </QueryState>
  );
}

function RunTable({ runs }: { runs: RunHeader[] }) {
  return (
    <TableWrap>
      <table aria-label="Forecast runs">
        <thead>
          <tr>
            <th>Run</th>
            <th>Origin</th>
            <th className="num">Days</th>
            <th className="num">Forecast / requested</th>
            <th>Status</th>
            <th>Policy</th>
            <th>Data as known at</th>
            <th>Generated</th>
            <th>Requested by</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.run_id}>
              <td>
                <Link to={`/runs/${r.run_id}`} className="num" title={r.run_id}>
                  {shortHash(r.run_id)}
                </Link>
              </td>
              <td className="num">{r.origin_date}</td>
              <td className="num">{r.horizon_days}</td>
              <td className="num">
                {r.series_produced} / {r.series_requested}
              </td>
              <td>
                <RunStatus status={r.status} />
              </td>
              <td>
                <code>
                  {r.policy_id} v{r.policy_version}
                </code>
              </td>
              <td className="num">{formatInstant(r.as_of)}</td>
              <td className="num">{formatInstant(r.generated_at)}</td>
              <td>{r.requested_by}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

// ---------------------------------------------------------------- one run

/** Product labels for ids in a run. Unknown ids (not in the first page) show the short id. */
function useProductNames(): Map<string, Product> {
  const products = useProducts("", 200);
  return new Map((products.data ?? []).map((p) => [p.id, p]));
}

function ProductLabel({ id, names }: { id: string; names: Map<string, Product> }) {
  const p = names.get(id);
  return p ? (
    <span title={id}>
      <strong className="num">{p.sku}</strong> <span className="muted small">{p.name}</span>
    </span>
  ) : (
    <span className="num" title={id}>
      {shortHash(id)}
    </span>
  );
}

const RESULT_TEXT: Record<VerifyResult["result"], string> = {
  match: "Match: recomputed at the stored knowledge time, every hash agrees.",
  match_within_tolerance:
    "Match within tolerance: another numeric platform; every number agrees within the stated relative tolerance.",
  mismatch: "Mismatch: the recomputation or the stored record differs.",
};

function VerifyPanel({ runId }: { runId: string }) {
  const verify = useVerifyRun();
  const v = verify.data;
  return (
    <div className="card">
      <SectionTitle
        aside={
          <button
            type="button"
            className="secondary"
            disabled={verify.isPending}
            onClick={() => {
              verify.mutate(runId);
            }}
          >
            {verify.isPending ? "Recomputing…" : "Verify this run"}
          </button>
        }
      >
        Replay verification
      </SectionTitle>
      <p className="muted small">
        Recomputes the run from the data as known at its stored knowledge time and compares it
        with the stored record. Data imported later does not change the answer. Nothing is written.
      </p>
      {verify.isError ? <ErrorPanel error={verify.error} /> : null}
      {v ? (
        <div
          className={`panel ${v.result === "mismatch" ? "panel-error" : "panel-info"}`}
          role="status"
          data-testid="verify-result"
        >
          <strong>{RESULT_TEXT[v.result]}</strong>
          <dl className="facts compact">
            <dt>Series compared</dt>
            <dd className="num">{v.series_compared}</dd>
            <dt>Knowledge time</dt>
            <dd className="num">{formatInstant(v.as_of)}</dd>
            <dt>Verified at</dt>
            <dd className="num">{formatInstant(v.verified_at)}</dd>
            <dt>Relative tolerance</dt>
            <dd className="num">{v.relative_tolerance}</dd>
            {v.first_difference ? (
              <>
                <dt>First difference</dt>
                <dd>
                  <code>{v.first_difference.field}</code>: stored{" "}
                  <code>{v.first_difference.stored ?? "absent"}</code>, recomputed{" "}
                  <code>{v.first_difference.recomputed ?? "absent"}</code>
                </dd>
              </>
            ) : null}
          </dl>
        </div>
      ) : null}
    </div>
  );
}

export function RunDetailPage() {
  const { runId } = useParams();
  const run = useRun(runId);
  const names = useProductNames();
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <div className="stack">
      <PageHeader
        eyebrow="Evidence & History"
        title="Forecast run"
        lede={
          <>
            An immutable stored run. <Link to="/history">← All runs</Link>
          </>
        }
      />
      <QueryState query={run} label="Loading run">
        {(r) => (
          <>
            <div className="grid-2">
              <section className="card" aria-label="Run">
                <SectionTitle aside={<RunStatus status={r.status} />}>
                  <span className="num">{shortHash(r.run_id)}</span>
                </SectionTitle>
                <dl className="facts compact">
                  <dt>Origin</dt>
                  <dd className="num">{r.origin_date} (forecasts start the next day)</dd>
                  <dt>Horizon</dt>
                  <dd className="num">{r.horizon_days} days</dd>
                  <dt>Data as known at</dt>
                  <dd className="num">{formatInstant(r.as_of)}</dd>
                  <dt>Generated</dt>
                  <dd className="num">{formatInstant(r.generated_at)}</dd>
                  <dt>Requested by</dt>
                  <dd>{r.requested_by}</dd>
                  <dt>Products</dt>
                  <dd className="num">
                    {r.series_produced} forecast of {r.series_requested} requested
                  </dd>
                  <dt>Values</dt>
                  <dd>
                    <ProvenanceBadge kind={r.value_kind} />{" "}
                    {r.data_origin === "demonstration" ? <Badge tone="demo">synthetic</Badge> : null}
                  </dd>
                </dl>
              </section>
              <section className="card" aria-label="Reproducibility">
                <SectionTitle>Reproducibility</SectionTitle>
                <dl className="facts compact">
                  <dt>Policy</dt>
                  <dd>
                    <code>
                      {r.policy_id} v{r.policy_version}
                    </code>
                  </dd>
                  <dt>Seed</dt>
                  <dd className="num">{r.seed}</dd>
                  <dt>Config hash</dt>
                  <dd>
                    <Hash value={r.config_sha256} />
                  </dd>
                  <dt>Request hash</dt>
                  <dd>
                    <Hash value={r.request_sha256} />
                  </dd>
                  <dt>Content hash</dt>
                  <dd>
                    <Hash value={r.content_sha256} />
                  </dd>
                  <dt>Run hash</dt>
                  <dd>
                    <Hash value={r.run_sha256} />
                  </dd>
                  <dt>Code version</dt>
                  <dd className="num">{r.code_version}</dd>
                  <dt>Lock hash</dt>
                  <dd className="num">{shortHash(r.lock_sha256)}</dd>
                  <dt>Platform</dt>
                  <dd className="num">
                    {Object.entries(r.platform)
                      .map(([k, v]) => `${k} ${v}`)
                      .join(" · ")}
                  </dd>
                </dl>
                <details className="more">
                  <summary>Full configuration</summary>
                  <pre>{JSON.stringify(r.config, null, 2)}</pre>
                </details>
              </section>
            </div>
            <VerifyPanel runId={r.run_id} />
            <section className="card" aria-label="Series">
              <SectionTitle>Results per product</SectionTitle>
              <SeriesTable series={r.series} selected={selected} onSelect={setSelected} names={names} />
            </section>
            {selected ? <SeriesDetail id={selected} names={names} /> : null}
          </>
        )}
      </QueryState>
    </div>
  );
}

function SeriesTable({
  series,
  selected,
  onSelect,
  names,
}: {
  series: StoredSeriesSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
  names: Map<string, Product>;
}) {
  return (
    <TableWrap>
      <table aria-label="Stored series">
        <thead>
          <tr>
            <th>Product</th>
            <th>Role</th>
            <th>Outcome</th>
            <th>Model</th>
            <th>Pattern</th>
            <th className="num">Days</th>
            <th>Output hash</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {series.map((s) => (
            <tr key={s.forecast_id} className={selected === s.forecast_id ? "selected" : ""}>
              <td>
                <ProductLabel id={s.product_id} names={names} />
              </td>
              <td>{s.role}</td>
              <td>
                {s.outcome === "produced" ? (
                  <Badge tone={s.degraded ? "bad" : "good"}>{s.degraded ? "degraded" : "forecast"}</Badge>
                ) : (
                  <span title={s.reason_text ?? ""}>
                    <Badge tone="warn">not forecast</Badge> <code>{s.reason_code}</code>
                  </span>
                )}
              </td>
              <td>{s.model_id ? <code>{`${s.model_id} v${s.model_version ?? ""}`}</code> : "—"}</td>
              <td>{s.series_class?.replaceAll("_", " ") ?? "—"}</td>
              <td className="num">{s.points}</td>
              <td className="num">{s.output_sha256 ? shortHash(s.output_sha256) : "—"}</td>
              <td>
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    onSelect(s.forecast_id);
                  }}
                >
                  Inspect
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

function SeriesDetail({ id, names }: { id: string; names: Map<string, Product> }) {
  const series = useStoredSeries(id);
  if (series.isPending) return <Loading label="Loading series" />;
  if (series.isError) return <ErrorPanel error={series.error} onRetry={() => void series.refetch()} />;
  const s = series.data;
  return (
    <section className="card" aria-label={`Stored series ${s.forecast_id}`}>
      <SectionTitle
        aside={
          <span className="badges">
            <Badge tone="neutral">{s.role}</Badge>
            {s.outcome === "produced" ? <ProvenanceBadge kind={s.value_kind} /> : <Badge tone="warn">not forecast</Badge>}
          </span>
        }
      >
        Series <span className="num">{shortHash(s.forecast_id)}</span>
      </SectionTitle>
      {s.outcome !== "produced" ? (
        <div className="panel panel-warn" role="note">
          <strong>Unknown demand: no forecast was made.</strong> {s.reason_text}{" "}
          <span className="muted">
            (<code>{s.reason_code}</code>)
          </span>
        </div>
      ) : null}
      <div className="grid-2">
        <dl className="facts compact">
          <dt>Product</dt>
          <dd>
            <ProductLabel id={s.product_id} names={names} />
          </dd>
          <dt>Base unit</dt>
          <dd>{s.base_unit}</dd>
          <dt>Input hash</dt>
          <dd>{s.input_sha256 ? <Hash value={s.input_sha256} /> : "none"}</dd>
          <dt>Output hash</dt>
          <dd>{s.output_sha256 ? <Hash value={s.output_sha256} /> : "none"}</dd>
          <dt>Source batches</dt>
          <dd>
            {s.input_batch_ids.length
              ? s.input_batch_ids.map((b) => (
                  <span key={b}>
                    <Link to={`/history/${b}`} className="num" title={b}>
                      {shortHash(b)}
                    </Link>{" "}
                  </span>
                ))
              : "none"}
          </dd>
          <dt>Series seed</dt>
          <dd className="num">{s.series_seed}</dd>
        </dl>
        <div>
          <h3>Model chain</h3>
          <TableWrap>
            <table aria-label="Model chain">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>Result</th>
                  <th>Why</th>
                </tr>
              </thead>
              <tbody>
                {s.fallback_chain.map((c) => (
                  <tr key={c.model_id}>
                    <td>
                      <code>
                        {c.model_id} v{c.version}
                      </code>
                    </td>
                    <td>{c.status.replaceAll("_", " ")}</td>
                    <td>{c.reasons.length ? c.reasons.join(", ") : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </div>
      </div>
      {s.forecast.length ? (
        <TableWrap>
          <table aria-label={`Stored forecast, in ${s.base_unit}`}>
            <caption>Stored estimates of demand per day, in {s.base_unit}, with their intervals.</caption>
            <thead>
              <tr>
                <th>Date</th>
                <th className="num">Median</th>
                {[...INTERVALS].reverse().map((b) => (
                  <th key={b.nominal} className="num">
                    {b.nominal}% interval
                  </th>
                ))}
                <th className="num">Mean</th>
              </tr>
            </thead>
            <tbody>
              {s.forecast.map((d) => (
                <tr key={d.target_date}>
                  <td className="num">{d.target_date}</td>
                  <td className="num">{d.median_base_qty}</td>
                  {[...INTERVALS].reverse().map((b) => (
                    <td key={b.nominal} className="num">
                      {d.quantiles[b.lo] ?? "?"}–{d.quantiles[b.hi] ?? "?"}
                    </td>
                  ))}
                  <td className="num">{d.mean_base_qty}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      ) : null}
    </section>
  );
}
