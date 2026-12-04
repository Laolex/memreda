import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { useDailySales, useDataQuality, useIssueCodes, useMe } from "../api/hooks";
import type { DataQuality, ProductQuality } from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import { DayStrip } from "../components/DayStrip";
import { QualityBar } from "../components/QualityBar";
import {
  Badge,
  DemoNotice,
  Empty,
  PageHeader,
  QuantityCell,
  QueryState,
  SectionTitle,
} from "../components/ui";
import { formatInstant, localInputToUtcIso, percent } from "../lib/format";

/** Always true, whatever the numbers say. Shown on every quality view. */
export const FIXED_CAVEATS: readonly string[] = [
  "Missing is not zero. A day without a row is unknown unless a file declared that it reported every sale for that day.",
  "Sales are not demand. Stock-outs can hide demand; only same-day zero stock counts are used as evidence, and nothing is estimated.",
  "Every number here is observed or derived from uploaded rows. No value in this workspace is an estimate.",
  "A stock count of zero marks a day as possibly censored. Days without a stock count cannot be assessed.",
];

export function QualityPage() {
  const { store } = useStoreSelection();
  const me = useMe();
  const [params, setParams] = useSearchParams();
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";
  const asOf = params.get("as_of") ?? "";
  const [asOfInput, setAsOfInput] = useState("");
  const quality = useDataQuality(store?.id ?? "", from, to, asOf);

  function set(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  }

  return (
    <div className="stack">
      <PageHeader eyebrow="Data Workspace" title="Data Quality" lede="Every product-day is observed, a true zero (inside a coverage claim) or unknown. Unknown is never counted as zero." />
      {me.data?.data_origin === "demonstration" ? <DemoNotice /> : null}
      {!store ? (
        <Empty title="No store selected">Create or select a store to inspect its data quality.</Empty>
      ) : (
        <>
          <section className="card">
            <div className="inline-form">
              <label>
                From
                <input
                  type="date"
                  value={from}
                  onChange={(e) => {
                    set("from", e.target.value);
                  }}
                />
              </label>
              <label>
                To
                <input
                  type="date"
                  value={to}
                  onChange={(e) => {
                    set("to", e.target.value);
                  }}
                />
              </label>
              <label>
                Known as of (UTC)
                <input
                  type="datetime-local"
                  step={1}
                  value={asOfInput}
                  onChange={(e) => {
                    setAsOfInput(e.target.value);
                    const iso = localInputToUtcIso(e.target.value);
                    set("as_of", iso ?? "");
                  }}
                />
              </label>
              {from || to || asOf ? (
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    setAsOfInput("");
                    setParams({}, { replace: true });
                  }}
                >
                  Reset
                </button>
              ) : null}
            </div>
            <p className="muted">
              Leave the dates empty for the whole period with data (at most 366 days). Leave “known
              as of” empty to see what is known now.
            </p>
          </section>
          {asOf ? (
            <p className="panel panel-info" role="status">
              Showing the data <strong>as it was known at {formatInstant(asOf)}</strong>, not the
              current data. Batches committed later, and batches withdrawn later, are shown as they
              were at that time.
            </p>
          ) : null}
          <QueryState query={quality} label="Computing data quality">
            {(q) => <QualityView q={q} storeId={store.id} asOf={asOf} />}
          </QueryState>
        </>
      )}
    </div>
  );
}

function QualityView({ q, storeId, asOf }: { q: DataQuality; storeId: string; asOf: string }) {
  const codes = useIssueCodes();
  const [open, setOpen] = useState<ProductQuality | undefined>();
  const t = q.totals;
  const errorCodes = new Set((codes.data ?? []).filter((c) => c.severity === "error").map((c) => c.code));
  const rejectedByCode = new Map<string, number>();
  let rejectedRows = 0;
  let duplicateGroups = 0;
  for (const b of q.batches) {
    rejectedRows += b.rows_rejected;
    duplicateGroups += b.duplicate_key_groups;
    for (const [code, n] of Object.entries(b.issues_by_code)) {
      if (errorCodes.has(code)) rejectedByCode.set(code, (rejectedByCode.get(code) ?? 0) + n);
    }
  }
  const title = (code: string) => codes.data?.find((c) => c.code === code)?.title ?? code;

  return (
    <>
      <section className="card stack" aria-labelledby="cov">
        <SectionTitle>
          <span id="cov">Coverage: what is known, what is zero, what is unknown</span>
        </SectionTitle>
        <p className="muted">
          Store {q.store.code} · {q.window_from && q.window_to ? `${q.window_from} to ${q.window_to}` : "no committed sales"}{" "}
          · as known at {formatInstant(q.as_of)} · each product-day counted once
        </p>
        <QualityBar
          counts={{ observed: t.observed_days, zero: t.observed_zero_days, missing: t.missing_days }}
        />
        <div>
          <h3>Limitations of these numbers</h3>
          <ul className="plain">
            {q.limitations.map((l) => (
              <li key={l.code}>
                <Badge tone={l.severity === "warning" ? "warn" : "info"}>{l.severity}</Badge> {l.message}
              </li>
            ))}
            {FIXED_CAVEATS.map((c) => (
              <li key={c} className="muted">
                {c}
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="card stack" aria-labelledby="byproduct">
        <SectionTitle>
          <span id="byproduct">By product</span>
        </SectionTitle>
        {q.products_truncated ? (
          <p className="warn-text">Only the first 500 products (by SKU) are included. These numbers are partial.</p>
        ) : null}
        {q.products.length === 0 ? (
          <Empty title="No products">Add products to the catalog first.</Empty>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Product</th>
                <th className="num">Observed days</th>
                <th className="num">True-zero days</th>
                <th className="num">Unknown days</th>
                <th className="num">Zero-stock days</th>
                <th className="num">No stock count</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {q.products.map((p) => (
                <tr key={p.product_id} className={open?.product_id === p.product_id ? "selected" : ""}>
                  <td>
                    <code>{p.sku}</code> <span className="muted">{p.name}</span>
                  </td>
                  <td className="num">{p.observed_days}</td>
                  <td className="num">{p.observed_zero_days}</td>
                  <td className="num">
                    {p.missing_days}{" "}
                    <span className="muted">({percent(p.missing_days, p.product_days)})</span>
                  </td>
                  <td className="num">
                    {p.possibly_censored_days > 0 ? (
                      <Badge tone="warn">{p.possibly_censored_days}</Badge>
                    ) : (
                      0
                    )}
                  </td>
                  <td className="num">{p.days_without_inventory_evidence}</td>
                  <td>
                    <button
                      type="button"
                      className="link"
                      aria-label={`${open?.product_id === p.product_id ? "Hide" : "Show"} days for ${p.sku}`}
                      disabled={p.product_days === 0}
                      onClick={() => {
                        setOpen(open?.product_id === p.product_id ? undefined : p);
                      }}
                    >
                      {open?.product_id === p.product_id ? "Hide days" : "Show days"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {open && q.window_from && q.window_to ? (
          <ProductDays storeId={storeId} product={open} from={q.window_from} to={q.window_to} asOf={asOf || q.as_of} />
        ) : null}
      </section>

      <section className="card stack" aria-labelledby="cens">
        <SectionTitle>
          <span id="cens">Potentially censored sales (stock-outs)</span>
        </SectionTitle>
        <p className="muted">
          Days on which a stock count showed zero on hand. Sales on these days may understate what
          customers wanted. Nothing is estimated: this only marks the days.
        </p>
        {q.censored_days.length === 0 ? (
          <Empty title="No zero-stock counts in this window">
            {t.days_without_inventory_evidence === t.product_days && t.product_days > 0
              ? "There are no stock counts at all, so stock-outs cannot be assessed."
              : "No product had a zero stock count on a day in this window."}
          </Empty>
        ) : (
          <>
            <table>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Product</th>
                  <th>Sales that day</th>
                </tr>
              </thead>
              <tbody>
                {q.censored_days.map((c) => {
                  const product = q.products.find((p) => p.product_id === c.product_id);
                  return (
                    <tr key={`${c.product_id}-${c.business_date}`}>
                      <td>{c.business_date}</td>
                      <td>
                        <code>{product?.sku ?? c.product_id}</code>
                      </td>
                      <td>
                        <QuantityCell status={c.status} quantity={c.quantity_base_qty} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {q.censored_days_total > q.censored_days.length ? (
              <p className="warn-text">
                Showing {q.censored_days.length} of {q.censored_days_total} days.
              </p>
            ) : null}
          </>
        )}
      </section>

      <section className="card stack" aria-labelledby="claims">
        <SectionTitle>
          <span id="claims">Completeness claims (the only source of true zeros)</span>
        </SectionTitle>
        {q.coverage_records.length === 0 ? (
          <Empty title="No file has declared a period complete">
            So no day can be a true zero: every day without a row is unknown.
          </Empty>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Declared complete</th>
                <th>Batch</th>
                <th>Recorded</th>
              </tr>
            </thead>
            <tbody>
              {q.coverage_records.map((c) => (
                <tr key={c.id}>
                  <td>
                    {c.start_date} → {c.end_date}
                  </td>
                  <td>
                    <Link to={`/history/${c.batch_id}`}>Open batch</Link>
                  </td>
                  <td>{formatInstant(c.recorded_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card stack" aria-labelledby="rej">
        <SectionTitle>
          <span id="rej">Rejected and duplicate records in committed files</span>
        </SectionTitle>
        {q.batches.length === 0 ? (
          <Empty title="No committed files known at this time" />
        ) : (
          <>
            <p>
              <strong>{rejectedRows}</strong> rows were rejected and left out;{" "}
              <strong>{duplicateGroups}</strong> duplicate group{duplicateGroups === 1 ? "" : "s"} (all
              rows of a duplicate group are rejected; none is chosen).
            </p>
            {rejectedByCode.size > 0 ? (
              <ul className="plain">
                {[...rejectedByCode.entries()]
                  .sort((a, b) => b[1] - a[1])
                  .map(([code, n]) => (
                    <li key={code}>
                      {n} × {title(code)} <code>{code}</code>
                    </li>
                  ))}
              </ul>
            ) : null}
            <table>
              <thead>
                <tr>
                  <th>Batch</th>
                  <th>Kind</th>
                  <th>Source</th>
                  <th>Committed</th>
                  <th className="num">Accepted</th>
                  <th className="num">Rejected</th>
                  <th className="num">Warnings</th>
                </tr>
              </thead>
              <tbody>
                {q.batches.map((b) => (
                  <tr key={b.batch_id}>
                    <td>
                      <Link to={`/history/${b.batch_id}`}>Open</Link>
                    </td>
                    <td>{b.dataset_kind}</td>
                    <td>{b.origin === "seed" ? <Badge tone="demo">Demo (seeded)</Badge> : "Uploaded"}</td>
                    <td>{formatInstant(b.committed_at)}</td>
                    <td className="num">{b.rows_accepted}</td>
                    <td className="num">{b.rows_rejected}</td>
                    <td className="num">{b.rows_with_warnings}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
        {q.pending_batches > 0 ? (
          <p className="muted">
            {q.pending_batches} uploaded or validated file(s) are waiting for a decision and are
            not part of these numbers. <Link to="/import">Review them</Link>.
          </p>
        ) : null}
      </section>
    </>
  );
}

function ProductDays({
  storeId,
  product,
  from,
  to,
  asOf,
}: {
  storeId: string;
  product: ProductQuality;
  from: string;
  to: string;
  asOf: string;
}) {
  const days = useDailySales(storeId, product.product_id, from, to, asOf);
  return (
    <div className="stack">
      <h3>
        {product.sku} · {from} to {to}
      </h3>
      <QueryState query={days} label="Loading days">
        {(page) => <DayStrip entries={page.entries} />}
      </QueryState>
    </div>
  );
}
