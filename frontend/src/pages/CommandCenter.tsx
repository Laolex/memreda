import { Link } from "react-router-dom";

import {
  useBatches,
  useCatalogFindings,
  useCatalogSummary,
  useRun,
  useRuns,
  useDataQuality,
  useUnresolved,
} from "../api/hooks";
import { useStoreSelection } from "../auth/store-selection";
import { QualityBar } from "../components/QualityBar";
import {
  Badge,
  Empty,
  PageHeader,
  StatTile,
  OriginBadge,
  QueryState,
  SectionTitle,
  StateBadge,
} from "../components/ui";
import { formatInstant } from "../lib/format";
import { CreateStoreForm } from "./CreateStoreForm";

export function CommandCenter() {
  const { store, loading } = useStoreSelection();
  const summary = useCatalogSummary();
  const findings = useCatalogFindings();
  const storeId = store?.id ?? "";
  const batches = useBatches(storeId, [], 5);
  const quality = useDataQuality(storeId, "", "", "");
  const unresolved = useUnresolved(storeId);
  const runs = useRuns(storeId, 1);
  const latest = runs.data?.items[0];
  const totals = quality.data?.totals;
  const knownDays = totals ? totals.observed_days + totals.observed_zero_days : 0;
  const allDays = totals ? knownDays + totals.missing_days : 0;
  const known =
    totals && allDays > 0
      ? { known: knownDays, total: allDays, pct: ((100 * knownDays) / allDays).toFixed(0) }
      : null;

  return (
    <div className="stack">
      <PageHeader
        eyebrow="Overview"
        title="Overview"
        lede={
          store
            ? `${store.code} · ${store.name} (${store.timezone}). Unreliable retail data in, explainable forecasts out: unknown days stay unknown, and every number leads back to its source row.`
            : "Unreliable retail data in, explainable forecasts out."
        }
        actions={
          <Link to="/oracle" className="button-link">
            Open ORACLE
          </Link>
        }
      />
      <div className="tiles" aria-label="Key figures">
        <StatTile
          label="Products"
          value={summary.data ? summary.data.products : "…"}
          note={summary.data ? `${String(summary.data.aliases)} POS aliases` : undefined}
        />
        <StatTile
          label="Product-days known"
          value={known === null ? "—" : known.pct}
          unit={known === null ? undefined : "%"}
          note={
            known === null
              ? "No committed sales for this store"
              : `${String(known.known)} of ${String(known.total)} (observed or true zero)`
          }
        />
        <StatTile
          label="Unknown product-days"
          value={quality.data ? quality.data.totals.missing_days : "…"}
          tone={quality.data && quality.data.totals.missing_days > 0 ? "warn" : undefined}
          note="Never counted as zero"
        />
        <StatTile
          label="Latest forecast run"
          value={latest ? `${String(latest.series_produced)}/${String(latest.series_requested)}` : "—"}
          note={
            latest
              ? `products forecast, origin ${latest.origin_date}`
              : runs.isPending
                ? "Loading…"
                : "No stored run for this store"
          }
        />
      </div>
      {latest ? <LatestRunCard runId={latest.run_id} /> : null}

      {!loading && !store ? (
        <section className="card">
          <Empty title="This tenant has no stores yet">
            A store is needed before data can be imported. Create one to begin.
          </Empty>
          <CreateStoreForm />
        </section>
      ) : null}

      <div className="grid-2">
        <section className="card" aria-labelledby="cat">
          <SectionTitle aside={<Link to="/catalog">Open catalog</Link>}>
            <span id="cat">Catalog status</span>
          </SectionTitle>
          <QueryState query={summary} label="Loading catalog">
            {(s) => (
              <>
                <dl className="facts compact">
                  <dt>Products</dt>
                  <dd>{s.products}</dd>
                  <dt>POS aliases</dt>
                  <dd>{s.aliases}</dd>
                  <dt>Unit conversions</dt>
                  <dd>{s.unit_conversions}</dd>
                  <dt>Suppliers · terms</dt>
                  <dd>
                    {s.suppliers} · {s.supplier_terms}
                  </dd>
                </dl>
                {s.products === 0 ? (
                  <Empty title="The catalog is empty">
                    Products are created through the API or the seeder; see the README.
                  </Empty>
                ) : null}
              </>
            )}
          </QueryState>
          <QueryState query={findings} label="Checking catalog">
            {(list) =>
              list.length === 0 ? (
                <p className="good-text">No catalog gaps found.</p>
              ) : (
                <p>
                  <Badge tone={list.some((f) => f.severity === "warning") ? "warn" : "info"}>
                    {list.length} catalog {list.length === 1 ? "check" : "checks"}
                  </Badge>{" "}
                  <span className="muted">Informational. Nothing here blocks an import.</span>
                </p>
              )
            }
          </QueryState>
        </section>

        <section className="card" aria-labelledby="dq">
          <SectionTitle aside={<Link to="/quality">Open data quality</Link>}>
            <span id="dq">Data quality overview</span>
          </SectionTitle>
          {!store ? (
            <p className="muted">Select a store to see its data quality.</p>
          ) : (
            <QueryState query={quality} label="Computing data quality">
              {(q) => (
                <>
                  <p className="muted">
                    {q.window_from && q.window_to
                      ? `Window ${q.window_from} to ${q.window_to}, as known at ${formatInstant(q.as_of)}.`
                      : "No committed sales yet for this store."}
                  </p>
                  <QualityBar
                    counts={{
                      observed: q.totals.observed_days,
                      zero: q.totals.observed_zero_days,
                      missing: q.totals.missing_days,
                    }}
                  />
                  {q.limitations.slice(0, 1).map((l) => (
                    <p key={l.code} className={l.severity === "warning" ? "warn-text" : "muted"}>
                      {l.message}
                    </p>
                  ))}
                </>
              )}
            </QueryState>
          )}
        </section>
      </div>

      <section className="card" aria-labelledby="act">
        <SectionTitle aside={<Link to="/history">All history</Link>}>
          <span id="act">Recent ingestion activity</span>
        </SectionTitle>
        {!store ? (
          <p className="muted">Select a store to see its imports.</p>
        ) : (
          <QueryState
            query={batches}
            label="Loading imports"
            isEmpty={(p) => p.items.length === 0}
            empty={
              <Empty title="No files imported for this store yet">
                <Link to="/import">Import your first CSV file</Link>.
              </Empty>
            }
          >
            {(page) => (
              <table>
                <thead>
                  <tr>
                    <th>File</th>
                    <th>Type</th>
                    <th>Status</th>
                    <th>Source</th>
                    <th className="num">Rows (accepted / rejected)</th>
                    <th>Created</th>
                  </tr>
                </thead>
                <tbody>
                  {page.items.map((b) => (
                    <tr key={b.id}>
                      <td>
                        <Link to={`/history/${b.id}`}>{b.original_filename ?? "(unnamed)"}</Link>
                      </td>
                      <td>{b.dataset_kind}</td>
                      <td>
                        <StateBadge state={b.state} />
                      </td>
                      <td>
                        <OriginBadge origin={b.origin} />
                      </td>
                      <td className="num">
                        {b.latest_validation
                          ? `${String(b.latest_validation.rows_accepted)} / ${String(b.latest_validation.rows_rejected)}`
                          : "—"}
                      </td>
                      <td>{formatInstant(b.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </QueryState>
        )}
        <QueryState query={unresolved}>
          {(list) =>
            list.length > 0 ? (
              <p className="warn-text">
                {list.length} value{list.length === 1 ? "" : "s"} in uncommitted files could not be
                matched to the catalog. <Link to="/catalog">Review them in the catalog</Link>.
              </p>
            ) : null
          }
        </QueryState>
      </section>
    </div>
  );
}

/** Forecast coverage of the latest stored run: how many products were forecast, and why the
 * others were not. Counts come from the stored run, not from a new computation. */
function LatestRunCard({ runId }: { runId: string }) {
  const run = useRun(runId);
  return (
    <section className="card" aria-labelledby="latest-run">
      <SectionTitle aside={<Link to={`/runs/${runId}`}>Open run</Link>}>
        <span id="latest-run">Forecast coverage (latest stored run)</span>
      </SectionTitle>
      <QueryState query={run} label="Loading run">
        {(r) => {
          const primaries = r.series.filter((x) => x.role === "primary");
          const reasons = new Map<string, number>();
          for (const x of primaries) {
            if (x.outcome !== "produced") {
              const code = x.reason_code ?? "unknown";
              reasons.set(code, (reasons.get(code) ?? 0) + 1);
            }
          }
          const models = new Map<string, number>();
          for (const x of primaries) {
            if (x.model_id) models.set(x.model_id, (models.get(x.model_id) ?? 0) + 1);
          }
          return (
            <div className="grid-3">
              <div>
                <h3>Eligibility</h3>
                <p className="muted small">
                  {r.series_produced} of {r.series_requested} products forecast · origin {r.origin_date}{" "}
                  · data as known at {formatInstant(r.as_of)}
                </p>
                <QualityBarLike produced={r.series_produced} total={r.series_requested} />
              </div>
              <div>
                <h3>Why products were not forecast</h3>
                {reasons.size === 0 ? (
                  <p className="muted small">Every requested product was forecast.</p>
                ) : (
                  <ul className="reasons">
                    {[...reasons.entries()].map(([code, n]) => (
                      <li key={code}>
                        <code>{code}</code>
                        <span className="num">{n}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              <div>
                <h3>Models used</h3>
                <ul className="reasons">
                  {[...models.entries()].map(([m, n]) => (
                    <li key={m}>
                      <code>{m}</code>
                      <span className="num">{n}</span>
                    </li>
                  ))}
                </ul>
                <p className="muted small">
                  Policy <code>{r.policy_id}</code> v{r.policy_version}
                </p>
              </div>
            </div>
          );
        }}
      </QueryState>
    </section>
  );
}

function QualityBarLike({ produced, total }: { produced: number; total: number }) {
  const pct = total > 0 ? (100 * produced) / total : 0;
  return (
    <div className="qbar" role="img" aria-label={`${String(produced)} of ${String(total)} products forecast`}>
      <span className="qseg qseg-observed" style={{ width: `${String(pct)}%` }} />
      <span className="qseg" style={{ width: `${String(100 - pct)}%`, background: "var(--warn-soft)" }} />
    </div>
  );
}
