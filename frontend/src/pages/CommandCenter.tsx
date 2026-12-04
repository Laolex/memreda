import { Link } from "react-router-dom";

import {
  useBatches,
  useCatalogFindings,
  useCatalogSummary,
  useDataQuality,
  useMe,
  useUnresolved,
} from "../api/hooks";
import { useStoreSelection } from "../auth/store-selection";
import { QualityBar } from "../components/QualityBar";
import {
  Badge,
  DemoNotice,
  Empty,
  OriginBadge,
  QueryState,
  SectionTitle,
  StateBadge,
} from "../components/ui";
import { formatInstant } from "../lib/format";
import { CreateStoreForm } from "./CreateStoreForm";

export function CommandCenter() {
  const me = useMe();
  const { store, loading } = useStoreSelection();
  const summary = useCatalogSummary();
  const findings = useCatalogFindings();
  const storeId = store?.id ?? "";
  const batches = useBatches(storeId, [], 5);
  const quality = useDataQuality(storeId, "", "", "");
  const unresolved = useUnresolved(storeId);
  const demo = me.data?.data_origin === "demonstration";

  return (
    <div className="stack">
      <div>
        <h1>Overview</h1>
        <p className="muted lede">
          Memreda turns unreliable retail data into explainable probabilistic forecasts with
          traceable evidence. Missing days stay unknown, every forecast carries its uncertainty,
          and every number leads back to the source row it came from.
        </p>
      </div>
      <ol className="flow" aria-label="How Memreda works">
        <li>
          <Link to="/import">Data</Link>
          <span>Import CSV exports; every row is kept and checked</span>
        </li>
        <li>
          <Link to="/quality">Quality</Link>
          <span>Observed, true zero, or unknown, day by day</span>
        </li>
        <li>
          <Link to="/oracle">ORACLE</Link>
          <span>Forecast distributions, not single numbers</span>
        </li>
        <li>
          <Link to="/evaluation">Evaluation</Link>
          <span>Scored against later data, with its caveats</span>
        </li>
        <li>
          <Link to="/history">Evidence</Link>
          <span>Hashes and lineage behind every value</span>
        </li>
      </ol>

      <section className="card" aria-labelledby="ctx">
        <SectionTitle>
          <span id="ctx">Tenant and store</span>
        </SectionTitle>
        <QueryState query={me}>
          {(m) => (
            <dl className="facts">
              <dt>Tenant</dt>
              <dd>
                {m.tenant_name}{" "}
                <Badge tone={m.data_origin === "demonstration" ? "demo" : "good"}>
                  {m.data_origin === "demonstration" ? "Demonstration data" : "Live data"}
                </Badge>
              </dd>
              <dt>Store</dt>
              <dd>
                {store ? `${store.code} · ${store.name} (${store.timezone})` : "No store selected"}
              </dd>
              <dt>Signed in as</dt>
              <dd>
                {m.subject} ({m.roles.join(", ")})
              </dd>
            </dl>
          )}
        </QueryState>
        {demo ? (
          <DemoNotice>
            Everything below was produced by the demo seeder from synthetic files. Sign in to a
            live tenant to see real data.
          </DemoNotice>
        ) : null}
      </section>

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
                  {q.limitations.slice(0, 3).map((l) => (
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
