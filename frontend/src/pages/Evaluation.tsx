import { useMemo, useState } from "react";
import { useBacktest, useProducts } from "../api/hooks";
import type { Backtest } from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import {
  Badge,
  Empty,
  ErrorPanel,
  InsufficientEvidence,
  Loading,
  PageHeader,
  SectionTitle,
  TableWrap,
} from "../components/ui";
import {
  COVERAGE_LEVELS,
  fixed,
  intervalVerdict,
  pct,
  readBacktest,
  type BacktestModelRow,
} from "../lib/backtest";
import { readBenchmark, signed, skillVerdict, type BenchmarkModelRow } from "../lib/benchmark";
import { shortHash } from "../lib/format";

const BENCHMARK = readBenchmark();

const VERDICT_TONE = { better: "good", worse: "bad", "no evidence": "neutral" } as const;

function Coverage({ row }: { row: BenchmarkModelRow }) {
  if (!row.coverage.length) return <span className="muted">not scored</span>;
  return (
    <span className="coverage">
      {row.coverage.map((c) => (
        <span
          key={c.interval}
          className={`cov cov-${c.verdict}`}
          title={`${c.interval}% interval held ${(c.rate * 100).toFixed(1)}% of actuals (${c.verdict.replaceAll("_", " ")})`}
        >
          <small>{c.interval}</small> {c.rate.toFixed(3)}
          {c.verdict === "under_covering" ? " ▼" : c.verdict === "over_covering" ? " ▲" : ""}
        </span>
      ))}
    </span>
  );
}

function Skill({ row }: { row: BenchmarkModelRow }) {
  if (row.isReference) return <span className="muted">reference</span>;
  if (!row.skill) return <span className="muted">not computable ({row.skillNullReason ?? "no value"})</span>;
  const verdict = skillVerdict(row.skill);
  return (
    <span>
      <span className="num">{signed(row.skill.value)}</span>
      {row.skill.interval ? (
        <span className="muted num">
          {" "}
          [{signed(row.skill.interval[0])}, {signed(row.skill.interval[1])}]
        </span>
      ) : null}{" "}
      {verdict ? <Badge tone={VERDICT_TONE[verdict]}>{verdict}</Badge> : null}
    </span>
  );
}

/** Evaluation workspace: what is known about forecast quality, and on what evidence. */
export function EvaluationPage() {
  const { meta, regimes } = BENCHMARK;
  const [regime, setRegime] = useState(regimes[0]?.regime ?? "");
  const current = regimes.find((r) => r.regime === regime) ?? regimes[0];
  return (
    <div className="stack">
      <PageHeader
        eyebrow="Evaluation Laboratory"
        title="Evaluation"
        lede="How good are the forecasts? Two kinds of evidence, each labelled with its scope. No real retailer's data has been evaluated."
      />
      <BacktestPanel />

      <section className="card" aria-labelledby="bench">
        <SectionTitle aside={<Badge tone="demo">SYNTHETIC DATA</Badge>}>
          <span id="bench">Model benchmark on synthetic regimes</span>
        </SectionTitle>
        <p className="muted">
          Generated data with a known answer, so each model can be measured against the truth.
          Pick a demand pattern:
        </p>
        <div className="tabs" role="tablist" aria-label="Regime">
          {regimes.map((r) => (
            <button
              key={r.regime}
              type="button"
              role="tab"
              aria-selected={r.regime === current?.regime}
              className={`tab${r.regime === current?.regime ? " active" : ""}`}
              onClick={() => {
                setRegime(r.regime);
              }}
            >
              {r.regime.replaceAll("_", " ")}
            </button>
          ))}
        </div>
        {current ? (
          <div role="tabpanel" aria-label={current.regime}>
            <p>
              <strong>{current.regime.replaceAll("_", " ")}</strong>: {current.description}.{" "}
              <span className="muted">
                Dataset SHA-256 <code>{shortHash(current.datasetSha256)}</code>
              </span>
            </p>
            <table className="bench-table">
              <thead>
                <tr>
                  <th>Model</th>
                  <th className="num">Folds scored</th>
                  <th className="num" title="Mean pinball loss divided by that of the true distribution. 1.000 is the floor.">
                    Loss / oracle
                  </th>
                  <th>Interval coverage (50 / 80 / 90 / 98)</th>
                  <th>Skill vs {meta.reference} [95%]</th>
                </tr>
              </thead>
              <tbody>
                {current.models.map((m) => (
                  <tr key={m.modelId}>
                    <td>
                      <code>{m.modelId}</code>
                    </td>
                    <td className="num">
                      {m.foldsScored}/{m.folds}
                      {m.mainUnavailable ? (
                        <div className="muted small">
                          {m.mainUnavailable.reason} ({m.mainUnavailable.count})
                        </div>
                      ) : null}
                    </td>
                    <td className="num">{m.lossVsOracle === null ? "—" : m.lossVsOracle.toFixed(3)}</td>
                    <td>
                      <Coverage row={m} />
                    </td>
                    <td>
                      <Skill row={m} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="muted small">
              ▲ over-covering (expected for whole-unit products) · ▼ under-covering (a defect). A
              skill interval containing 0 is no evidence either way.
            </p>
          </div>
        ) : null}
        <details className="more">
          <summary>How this was produced</summary>
          <p className="muted">
            {meta.seriesPerRegime} synthetic series per regime, {meta.origins} weekly origins,
            horizon {meta.horizonDays} days, seed {meta.seed}, code{" "}
            <code>{shortHash(meta.codeVersion)}</code>. Reproduce with{" "}
            <code>make report-benchmark</code>; full report in{" "}
            <code>docs/reports/oracle-benchmark-synthetic.md</code>. Several regimes come from the
            family <code>negbin</code> assumes, so its advantage there is partly by construction.
            The report was generated under <code>{meta.policyInProduction.split(" ")[0]}</code>.
            From these results a person revised the selection rule: <code>rule_v1</code> uses{" "}
            <code>negbin</code> for smooth products in a discrete unit and{" "}
            <code>historical_mean</code> otherwise. That rule is active now; the benchmark itself
            is unchanged.
          </p>
        </details>
      </section>
    </div>
  );
}

// ---------------------------------------------------------------- rolling-origin backtest

const MAX_FOLDS = 160;

function BacktestPanel() {
  const { store } = useStoreSelection();
  const products = useProducts("", 50);
  const backtest = useBacktest();
  const [origins, setOrigins] = useState(8);
  const [chosen, setChosen] = useState<Set<string> | null>(null);
  const maxProducts = Math.floor(MAX_FOLDS / origins);
  const all = useMemo(() => products.data ?? [], [products.data]);
  const selected = chosen ?? new Set(all.slice(0, maxProducts).map((p) => p.id));
  const toggle = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else if (next.size < maxProducts) next.add(id);
    setChosen(next);
  };
  return (
    <section className="card" aria-labelledby="backtest">
      <SectionTitle aside={<Badge tone="warn">Evidence class A · optimistic</Badge>}>
        <span id="backtest">Rolling-origin backtest on this store</span>
      </SectionTitle>
      <p className="muted small">
        Each model re-forecasts past weeks from only the days before each origin, and is scored
        against what was later recorded. Missing days are left out and counted, never scored as
        zero. Computed on request; nothing is stored.
      </p>
      {!store ? (
        <Empty title="No store selected">Select a store to run a backtest.</Empty>
      ) : products.isPending ? (
        <Loading label="Loading products" />
      ) : products.isError ? (
        <ErrorPanel error={products.error} onRetry={() => void products.refetch()} />
      ) : (
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            backtest.mutate({
              store_id: store.id,
              product_ids: [...selected],
              evidence_class: "A",
              horizon_days: 14,
              n_origins: origins,
              spacing_days: 7,
              seed: 0,
              origin_lag_hours: 6,
              maturity_days: 7,
              min_known_fraction: 0.8,
            });
          }}
        >
          <div className="inline-form">
            <label>
              Past origins
              <select
                value={origins}
                onChange={(e) => {
                  setOrigins(Number(e.target.value));
                  setChosen(null);
                }}
              >
                {[4, 8, 12].map((n) => (
                  <option key={n} value={n}>
                    {n} weekly origins
                  </option>
                ))}
              </select>
            </label>
            <span className="muted small">
              {selected.size} of {all.length} products selected (at most {maxProducts} with {origins}{" "}
              origins)
            </span>
            <button type="submit" disabled={selected.size === 0 || backtest.isPending}>
              {backtest.isPending ? "Running backtest…" : "Run backtest"}
            </button>
          </div>
          <details className="more">
            <summary>Choose products</summary>
            <ul className="plain product-pick" aria-label="Products to backtest">
              {all.map((p) => (
                <li key={p.id}>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={selected.has(p.id)}
                      disabled={!selected.has(p.id) && selected.size >= maxProducts}
                      onChange={() => {
                        toggle(p.id);
                      }}
                    />
                    <span>
                      <strong className="num">{p.sku}</strong> {p.name}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </details>
        </form>
      )}
      {backtest.isPending ? <Loading label="Scoring past forecasts" /> : null}
      {backtest.isError ? <ErrorPanel error={backtest.error} /> : null}
      {backtest.data ? <BacktestResult report={backtest.data} /> : null}
    </section>
  );
}

function BacktestResult({ report }: { report: Backtest }) {
  const rows = readBacktest(report);
  const baseline = rows.find((r) => r.isBaseline)?.modelId ?? "baseline";
  return (
    <div className="stack" data-testid="backtest-result">
      <div className="panel panel-warn" role="note">
        <strong>{report.notice.text}</strong> <span className="muted">({report.notice.code})</span>
      </div>
      <p className="muted small">
        Origins {report.origins[0]} to {report.origins[report.origins.length - 1]} · data as known at{" "}
        {new Date(report.as_of).toISOString().replace("T", " ").slice(0, 19)} UTC ·{" "}
        {report.data_origin === "demonstration" ? "synthetic demonstration data" : "live data"}
      </p>
      <TableWrap>
        <table aria-label="Backtest by model">
          <thead>
            <tr>
              <th>Model</th>
              <th className="num">Folds scored</th>
              <th className="num" title="Mean pinball loss across the nine quantiles. Lower is better.">
                Pinball loss
              </th>
              <th className="num" title="Mean absolute error of the median">
                MAE
              </th>
              <th className="num" title="Mean of forecast minus actual; positive means over-forecast">
                Bias
              </th>
              <th className="num">WAPE</th>
              <th>Interval coverage (50 / 80 / 90 / 98)</th>
              <th>Skill vs {baseline} [95%]</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <BacktestRow key={r.modelId} row={r} />
            ))}
          </tbody>
        </table>
      </TableWrap>
      <details className="more">
        <summary>Why some folds were not scored</summary>
        <TableWrap>
          <table aria-label="Folds not scored">
            <thead>
              <tr>
                <th>Model</th>
                <th>Reason</th>
                <th className="num">Folds</th>
              </tr>
            </thead>
            <tbody>
              {rows.flatMap((r) =>
                r.unavailable.map(([reason, n]) => (
                  <tr key={`${r.modelId}-${reason}`}>
                    <td>
                      <code>{r.modelId}</code>
                    </td>
                    <td>
                      <code>{reason}</code>
                    </td>
                    <td className="num">{n}</td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </TableWrap>
      </details>
    </div>
  );
}

function BacktestRow({ row }: { row: BacktestModelRow }) {
  if (row.withheld) {
    return (
      <tr>
        <td>
          <code>{row.modelId}</code>
        </td>
        <td className="num">
          {row.foldsScored}/{row.foldsEvaluated}
        </td>
        <td colSpan={6}>
          <InsufficientEvidence title="Withheld">
            {row.withheld.nTargets} of {row.withheld.minRequired} scored days needed for a reliable
            number.
          </InsufficientEvidence>
        </td>
      </tr>
    );
  }
  const verdict = row.skill ? intervalVerdict(row.skill.interval) : null;
  return (
    <tr>
      <td>
        <code>{row.modelId}</code>
        {row.isBaseline ? <span className="muted small"> (baseline)</span> : null}
      </td>
      <td className="num">
        {row.foldsScored}/{row.foldsEvaluated}
      </td>
      <td className="num">{fixed(row.pinball.value, 3)}</td>
      <td className="num">{fixed(row.mae.value)}</td>
      <td className="num">{row.bias.value === null ? "—" : (Number(row.bias.value) >= 0 ? "+" : "") + fixed(row.bias.value)}</td>
      <td className="num">{pct(row.wape.value)}</td>
      <td>
        <span className="coverage">
          {COVERAGE_LEVELS.map((level) => (
            <span key={level} className="cov" title={`${level}% interval held ${pct(row.coverage[level]?.value ?? null)} of ${String(row.coverage[level]?.n ?? 0)} actuals`}>
              <small>{level}</small> {pct(row.coverage[level]?.value ?? null, 0)}
            </span>
          ))}
        </span>
      </td>
      <td>
        {row.isBaseline ? (
          <span className="muted">reference</span>
        ) : !row.skill || row.skill.withheld || row.skill.value.value === null ? (
          <span className="muted">withheld ({row.skill?.value.nullReason ?? "too few days"})</span>
        ) : (
          <span>
            <span className="num">{pct(row.skill.value.value)}</span>
            {row.skill.interval ? (
              <span className="muted num">
                {" "}
                [{(row.skill.interval[0] * 100).toFixed(1)}, {(row.skill.interval[1] * 100).toFixed(1)}]
              </span>
            ) : null}{" "}
            {verdict ? (
              <Badge tone={verdict === "better" ? "good" : verdict === "worse" ? "bad" : "neutral"}>{verdict}</Badge>
            ) : null}
          </span>
        )}
      </td>
    </tr>
  );
}
