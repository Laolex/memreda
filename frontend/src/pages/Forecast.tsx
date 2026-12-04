import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useDataQuality, useForecastPreview, useMe, useProducts } from "../api/hooks";
import type {
  Preview,
  PreviewDay,
  PreviewFlag,
  PreviewRole,
  PreviewSeries,
  Product,
} from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import { ForecastChart } from "../components/ForecastChart";
import {
  Badge,
  DemoNotice,
  Empty,
  ErrorPanel,
  Hash,
  Loading,
  ProvenanceBadge,
  SectionTitle,
} from "../components/ui";
import {
  INTERVALS,
  MAX_PREVIEW_PRODUCTS,
  asPercent,
  defaultOrigin,
  formatMean,
  interval,
  maxOriginsFor,
  readComparison,
  sortFlags,
  type ComparisonView,
  type CoverageView,
  type SkillView,
} from "../lib/forecast";
import { formatInstant, shortHash } from "../lib/format";

const SEVERITY_TONE: Record<string, "bad" | "warn" | "info"> = {
  degraded: "bad",
  caution: "warn",
  info: "info",
};

/** Forecast Explorer v0 (design 10): a stateless preview of baseline forecasts for chosen SKUs. */
export function ForecastPage() {
  const me = useMe();
  const { store } = useStoreSelection();
  const preview = useForecastPreview();
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState<Map<string, Product>>(new Map());
  const [originInput, setOriginInput] = useState<string | null>(null);
  const [horizon, setHorizon] = useState(14);
  const [origins, setOrigins] = useState(4);
  const [historyDays, setHistoryDays] = useState(56);
  const products = useProducts(query, 50);
  // The last date with committed data for this store, as known now (the data-quality read).
  const quality = useDataQuality(store?.id ?? "", "", "", "");
  const latestData = quality.data?.window_to ?? null;

  const latestOrigin = useMemo(
    () => (me.data && store ? defaultOrigin(me.data.server_time, store.timezone) : null),
    [me.data, store],
  );
  const origin = originInput ?? latestOrigin ?? "";
  const maxOrigins = maxOriginsFor(chosen.size);
  const compareOrigins = Math.min(origins, maxOrigins);

  if (!store) {
    return (
      <div className="page">
        <h1>ORACLE</h1>
        <Empty title="No store yet">Create a store and import sales history first.</Empty>
      </div>
    );
  }

  const toggle = (p: Product) => {
    setChosen((current) => {
      const next = new Map(current);
      if (next.has(p.id)) next.delete(p.id);
      else if (next.size < MAX_PREVIEW_PRODUCTS) next.set(p.id, p);
      return next;
    });
  };

  const submit = () => {
    preview.mutate({
      store_id: store.id,
      product_ids: [...chosen.keys()],
      origin_date: origin,
      horizon_days: horizon,
      seed: 0,
      policy: "slice_v0",
      history_days: historyDays,
      compare: { origins: compareOrigins, spacing_days: 7 },
    });
  };

  return (
    <div className="page stack">
      <div>
        <h1>ORACLE</h1>
        <p className="muted">
          Demand forecasts for chosen products of {store.name}, computed on request from the sales
          history as it is known now. Nothing is stored. Every forecast is an estimate shown with
          its uncertainty; products that cannot be forecast say why.
        </p>
      </div>

      <form
        className="card"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <SectionTitle aside={<span className="muted">{chosen.size} of {MAX_PREVIEW_PRODUCTS} chosen</span>}>
          Products
        </SectionTitle>
        <label className="search">
          Find products
          <input
            type="search"
            value={query}
            placeholder="SKU, name or POS alias"
            onChange={(e) => {
              setQuery(e.target.value);
            }}
          />
        </label>
        {products.isPending ? (
          <Loading label="Loading products" />
        ) : products.isError ? (
          <ErrorPanel error={products.error} onRetry={() => void products.refetch()} />
        ) : products.data.length === 0 ? (
          <Empty title="No products match">Try another search, or add products in the Catalog.</Empty>
        ) : (
          <ul className="plain product-pick" aria-label="Products to forecast">
            {products.data.map((p) => (
              <li key={p.id}>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={chosen.has(p.id)}
                    disabled={!chosen.has(p.id) && chosen.size >= MAX_PREVIEW_PRODUCTS}
                    onChange={() => {
                      toggle(p);
                    }}
                  />
                  <span>
                    <strong>{p.sku}</strong> {p.name} <span className="muted">({p.base_unit})</span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
        )}
        <div className="inline-form">
          <div className="field-with-hint">
            <label>
              Forecast origin (last day of data used)
              <input
                type="date"
                value={origin}
                max={latestOrigin ?? undefined}
                onChange={(e) => {
                  setOriginInput(e.target.value || null);
                }}
              />
            </label>
            {latestData === null ? (
              quality.isSuccess ? (
                <span className="muted">No committed data for this store yet.</span>
              ) : null
            ) : latestData < origin ? (
              <span className="muted">
                Latest data for this store: {latestData}. Days after it are unknown, not zero.{" "}
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    setOriginInput(latestData);
                  }}
                >
                  Use the latest data date
                </button>
              </span>
            ) : null}
          </div>
          <label>
            Days ahead
            <select
              value={horizon}
              onChange={(e) => {
                setHorizon(Number(e.target.value));
              }}
            >
              {Array.from({ length: 28 }, (_, i) => i + 1).map((h) => (
                <option key={h} value={h}>
                  {h}
                </option>
              ))}
            </select>
          </label>
          <label>
            Baseline comparison
            <select
              value={compareOrigins}
              onChange={(e) => {
                setOrigins(Number(e.target.value));
              }}
            >
              <option value={0}>Off</option>
              {Array.from({ length: maxOrigins }, (_, i) => i + 1).map((n) => (
                <option key={n} value={n}>
                  {n} past {n === 1 ? "origin" : "origins"}
                </option>
              ))}
            </select>
          </label>
          <label>
            History shown
            <select
              value={historyDays}
              onChange={(e) => {
                setHistoryDays(Number(e.target.value));
              }}
            >
              <option value={28}>4 weeks</option>
              <option value={56}>8 weeks</option>
              <option value={120}>17 weeks</option>
            </select>
          </label>
          <button type="submit" disabled={chosen.size === 0 || !origin || preview.isPending}>
            {preview.isPending ? "Computing…" : "Compute forecast"}
          </button>
        </div>
        {chosen.size > 0 && maxOrigins < 8 ? (
          <p className="muted">
            With {chosen.size} products the comparison can use at most {maxOrigins} past origins
            (products × origins ≤ 80, to keep a preview quick).
          </p>
        ) : null}
      </form>

      {preview.isError ? <ErrorPanel error={preview.error} onRetry={submit} /> : null}
      {preview.isPending ? <Loading label="Computing forecasts" /> : null}
      {preview.isSuccess ? <PreviewResult preview={preview.data} /> : null}
    </div>
  );
}

// ---------------------------------------------------------------- the result
function PreviewResult({ preview }: { preview: Preview }) {
  const comparison = readComparison(preview.comparison);
  const unknownMeta = preview.run_metadata.flags;
  return (
    <section className="stack" aria-label="Forecast result">
      <div className="card">
        <SectionTitle
          aside={
            <span className="badges">
              <Badge tone="info" title="Computed on request. Not saved; the same request gives the same content hash.">
                Not stored
              </Badge>{" "}
              <ProvenanceBadge kind={preview.value_kind} />
            </span>
          }
        >
          Forecast preview
        </SectionTitle>
        {preview.data_origin === "demonstration" ? (
          <DemoNotice>Synthetic demonstration data. These forecasts describe nothing real.</DemoNotice>
        ) : null}
        <dl className="facts compact">
          <dt>Products</dt>
          <dd>
            {preview.counts.produced} forecast, {preview.counts.not_produced} not forecast, of{" "}
            {preview.counts.requested}
          </dd>
          <dt>Origin</dt>
          <dd>{preview.origin_date} (forecasts start the next day)</dd>
          <dt>Data as known at</dt>
          <dd>{formatInstant(preview.as_of)}</dd>
          <dt>Policy</dt>
          <dd>
            <code>{preview.policy.policy_id}</code> version {preview.policy.version}
          </dd>
          <dt>Content hash</dt>
          <dd>
            <Hash value={preview.content_sha256} />
          </dd>
          <dt>Code version</dt>
          <dd>
            {preview.run_metadata.code_version}
            {unknownMeta.length ? <span className="muted"> ({unknownMeta.join(", ")})</span> : null}
          </dd>
        </dl>
      </div>
      {comparison ? <ComparisonPanel view={comparison} /> : null}
      {preview.series.map((s) => (
        <SeriesCard key={s.product.id} series={s} preview={preview} />
      ))}
    </section>
  );
}

// ---------------------------------------------------------------- the baseline comparison
function skillText(view: SkillView | null, baselineId: string): string {
  if (!view) return "Not available.";
  if (view.withheld) {
    return `Withheld: ${view.n} of ${view.needed} scored days needed for a reliable number.`;
  }
  if (view.skill === null) return `Undefined (${view.nullReason ?? "no value"}).`;
  const pct = asPercent(view.skill);
  const ivl = view.interval
    ? `, interval ${(view.interval[0] * 100).toFixed(1)}% to ${(view.interval[1] * 100).toFixed(1)}%`
    : "";
  const direction = Number(view.skill) >= 0 ? "lower" : "higher";
  return `${pct ?? view.skill} ${direction} loss than ${baselineId}${ivl}, on ${view.nCommon} days across ${view.nSeries} products.`;
}

function coverageText(view: CoverageView | undefined): string {
  if (!view) return "Not available.";
  if (view.withheld) return `Withheld: ${view.n} of ${view.needed} scored days needed.`;
  const parts = ["80", "90"].map((k) => `${k}% interval held ${asPercent(view.coverage[k] ?? null) ?? "?"}`);
  return `${parts.join("; ")} (${view.n} days).`;
}

function ComparisonPanel({ view }: { view: ComparisonView }) {
  return (
    <div className="card panel-warn" data-testid="comparison">
      <SectionTitle
        aside={
          <Badge tone="warn" title={view.evidenceClass}>
            Evidence class A · optimistic
          </Badge>
        }
      >
        Comparison with the baseline
      </SectionTitle>
      <p>
        <strong>{view.notice.text}</strong> <span className="muted">({view.notice.code})</span>
      </p>
      <p className="muted">
        Each model forecast earlier periods of this data from the days before them, and was scored
        against what was later recorded. Lower loss is better. Groups under {view.minPoints} scored
        days are withheld.
      </p>
      <table>
        <thead>
          <tr>
            <th>Model</th>
            <th>Against {view.baselineId}</th>
            <th>Interval coverage</th>
          </tr>
        </thead>
        <tbody>
          {view.comparisons.map((c) => (
            <tr key={c.modelId}>
              <td>
                <code>{c.modelId}</code>
              </td>
              <td>{skillText(c.pooled, view.baselineId)}</td>
              <td>{coverageText(view.coverage[c.modelId])}</td>
            </tr>
          ))}
          <tr>
            <td>
              <code>{view.baselineId}</code> <span className="muted">(baseline)</span>
            </td>
            <td>—</td>
            <td>{coverageText(view.coverage[view.baselineId])}</td>
          </tr>
        </tbody>
      </table>
      {view.comparisons.every((c) => c.pooled?.withheld !== false) ? (
        <p>
          Every comparison is withheld: too few past days could be scored. Choose more products or
          more past origins (up to products × origins = 80) to get a number.
        </p>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------- one product
function Flags({ flags }: { flags: readonly PreviewFlag[] }) {
  if (!flags.length) return null;
  return (
    <ul className="plain flags">
      {sortFlags(flags).map((f) => (
        <li key={f.code}>
          <Badge tone={SEVERITY_TONE[f.severity] ?? "info"}>{f.severity}</Badge> {f.text}
        </li>
      ))}
    </ul>
  );
}

function DataSummary({ summary }: { summary: Record<string, unknown> | null | undefined }) {
  if (!summary) return null;
  const n = (k: string): number | null => {
    const v = summary[k];
    return typeof v === "number" ? v : null;
  };
  const s = (k: string): string | null => {
    const v = summary[k];
    return typeof v === "string" ? v : null;
  };
  return (
    <dl className="facts compact">
      <dt>Days in the window</dt>
      <dd>{n("window_days")}</dd>
      <dt>Usable days</dt>
      <dd>
        {n("n_usable")} ({n("n_positive")} with sales, {n("n_zero")} with zero sales)
      </dd>
      <dt>Left out</dt>
      <dd>
        {n("n_missing")} missing (unknown, not zero), {n("n_censored")} zero stock counted,{" "}
        {n("n_pre_exposure")} before the first sale or stock
      </dd>
      <dt>Selling pattern</dt>
      <dd>{s("series_class")?.replaceAll("_", " ")}</dd>
    </dl>
  );
}

function ForecastTable({ days, unit }: { days: readonly PreviewDay[]; unit: string }) {
  return (
    <table className="forecast-table">
      <caption>
        Estimated demand per day, in {unit}. Every value is a model estimate, shown with its
        intervals.
      </caption>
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
        {days.map((d) => (
          <tr key={d.target_date}>
            <td>{d.target_date}</td>
            <td className="num">{d.median_base_qty}</td>
            {[...INTERVALS].reverse().map((b) => (
              <td key={b.nominal} className="num">
                {interval(d, b.lo, b.hi)}
              </td>
            ))}
            <td className="num" title={`exact: ${d.mean_base_qty}`}>
              {formatMean(d.mean_base_qty)}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ModelPanel({ role }: { role: PreviewRole }) {
  return (
    <details>
      <summary>
        Model: <code>{role.model_id}</code> version {role.model_version}
        {role.model_id !== role.requested_model ? (
          <>
            {" "}
            (requested <code>{role.requested_model}</code>)
          </>
        ) : null}
      </summary>
      <table>
        <thead>
          <tr>
            <th>Model tried</th>
            <th>Result</th>
            <th>Why</th>
          </tr>
        </thead>
        <tbody>
          {role.fallback_chain.map((c) => (
            <tr key={c.model_id}>
              <td>
                <code>{c.model_id}</code> v{c.version}
              </td>
              <td>{c.status}</td>
              <td>{c.reasons.length ? c.reasons.join(", ") : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <pre>{JSON.stringify(role.params, null, 2)}</pre>
    </details>
  );
}

function SeriesCard({ series, preview }: { series: PreviewSeries; preview: Preview }) {
  const [showBaseline, setShowBaseline] = useState(false);
  const { product, primary, baseline } = series;
  const produced = series.outcome === "produced";
  const tail = primary.flags.some((f) => f.code === "tail_levels_extrapolated");
  return (
    <article className="card" aria-label={`Forecast for ${product.sku}`}>
      <SectionTitle
        aside={
          produced ? (
            <span className="badges">
              <ProvenanceBadge kind="estimated" />{" "}
              {primary.degraded ? <Badge tone="bad">degraded</Badge> : null}
            </span>
          ) : (
            <Badge tone="warn">No forecast</Badge>
          )
        }
      >
        {product.sku} <span className="muted">{product.name}</span>
      </SectionTitle>

      <div className="series-grid">
      <div className="series-main">
      {produced ? null : (
        <div className="panel panel-warn" role="note">
          <strong>Unknown demand: no forecast is made.</strong> {series.reason_text}{" "}
          <span className="muted">
            (<code>{series.reason_code}</code>)
          </span>
        </div>
      )}

      <ForecastChart
        history={series.history}
        forecast={primary.forecast}
        baseline={showBaseline && baseline ? baseline.forecast : null}
        discrete={product.is_discrete}
        sku={product.sku}
        tailExtrapolated={tail}
      />

      {produced ? (
        <>
          <div className="inline-form">
            {baseline?.outcome === "produced" ? (
              <label className="check">
                <input
                  type="checkbox"
                  checked={showBaseline}
                  onChange={(e) => {
                    setShowBaseline(e.target.checked);
                  }}
                />
                Show the baseline ({baseline.model_id}) median
              </label>
            ) : (
              <span className="muted">No baseline forecast for this product.</span>
            )}
          </div>
          <ForecastTable days={primary.forecast} unit={product.base_unit} />
          <p className="muted">
            Totals over several days are not shown: this model gives each day its own distribution
            and no joint one, and adding daily quantiles would be wrong.
          </p>
          <ModelPanel role={primary} />
        </>
      ) : null}

      {/* No model ran for a product that is not forecast, so a note about model settings
          would mislead; the data flags still apply. */}
      <Flags
        flags={
          produced ? primary.flags : primary.flags.filter((f) => f.code !== "params_default_unvalidated")
        }
      />
      <DataSummary summary={series.data_summary} />
      </div>
      <EvidencePanel series={series} preview={preview} />
      </div>
    </article>
  );
}

// ---------------------------------------------------------------- evidence for one forecast
/** Option A of the Evidence decision: provenance beside each forecast, computed with it. */
function EvidencePanel({ series, preview }: { series: PreviewSeries; preview: Preview }) {
  const { provenance } = series;
  return (
    <aside className="evidence" aria-label={`Evidence for ${series.product.sku}`}>
      <h3>Evidence</h3>
      <p className="muted small">Computed on request, not stored.</p>
      <dl className="facts compact">
        <dt>Read from</dt>
        <dd>
          {provenance.input_batch_ids.length ? (
            <ul className="plain">
              {provenance.input_batch_ids.map((b) => (
                <li key={b}>
                  <Link to={`/history/${b}`} title={b}>
                    batch {shortHash(b)}
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            "no batches"
          )}
        </dd>
        <dt>Data as known at</dt>
        <dd>{formatInstant(preview.as_of)}</dd>
        <dt>Input hash</dt>
        <dd>{provenance.input_sha256 ? <Hash value={provenance.input_sha256} /> : "none"}</dd>
        <dt>Output hash</dt>
        <dd>{series.primary.output_sha256 ? <Hash value={series.primary.output_sha256} /> : "none"}</dd>
        <dt>Model</dt>
        <dd>
          {series.primary.model_id ? (
            <>
              <code>{series.primary.model_id}</code> v{series.primary.model_version}
            </>
          ) : (
            "none ran"
          )}
        </dd>
        <dt>Policy</dt>
        <dd>
          <code>{preview.policy.policy_id}</code> v{preview.policy.version}
        </dd>
        <dt>Seed</dt>
        <dd>
          <code>{provenance.series_seed}</code>
        </dd>
        <dt>Code</dt>
        <dd>
          <code>{shortHash(preview.run_metadata.code_version)}</code>
        </dd>
      </dl>
      <p className="muted small">
        The same request on the same data gives the same hashes. Each batch opens its source
        file hash and raw rows.
      </p>
    </aside>
  );
}
