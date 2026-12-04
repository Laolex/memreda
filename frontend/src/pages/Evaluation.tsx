import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, SectionTitle } from "../components/ui";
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
      <div>
        <h1>Evaluation</h1>
        <p className="muted lede">
          How good are the forecasts? Two kinds of evidence, each labelled. No real
          retailer&apos;s data has been evaluated.
        </p>
      </div>

      <section className="card" aria-labelledby="live-eval">
        <SectionTitle aside={<Badge tone="warn">Evidence class A · optimistic</Badge>}>
          <span id="live-eval">On this tenant&apos;s data: rolling-origin comparison</span>
        </SectionTitle>
        <p>
          In <Link to="/oracle">ORACLE</Link>, each forecast also re-forecasts past weeks and scores
          them against what was later recorded. Missing days are left out, never scored as zero.
        </p>
        <details className="more">
          <summary>Why it is labelled optimistic</summary>
          <p className="muted">
            Past weeks are re-forecast from the data as it is known now, which is more complete
            than what was known then (late rows, later coverage claims and retractions are already
            applied). It ranks models on this data; it cannot tell you the error to expect in
            production. Groups with too few scored days are withheld rather than shown as a number.
          </p>
        </details>
      </section>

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
            Production policy: <code>{meta.policyInProduction}</code>. A revised selection rule was
            approved by a person after this benchmark and is not active yet.
          </p>
        </details>
      </section>
    </div>
  );
}
