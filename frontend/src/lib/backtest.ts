/** Reads a backtest report (``POST /api/v1/backtests``) into rows for the Evaluation Laboratory.
 * The server computes every number; this only selects and labels them. */
import type { Backtest } from "../api/types";

type Json = Record<string, unknown>;
const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});

export interface MetricValue {
  value: string | null;
  nullReason: string | null;
  n: number;
}

function metric(v: unknown): MetricValue {
  const m = obj(v);
  return {
    value: typeof m.value === "string" ? m.value : null,
    nullReason: typeof m.null_reason === "string" ? m.null_reason : null,
    n: typeof m.n === "number" ? m.n : 0,
  };
}

export interface BacktestModelRow {
  modelId: string;
  isBaseline: boolean;
  foldsScored: number;
  foldsEvaluated: number;
  unavailable: [string, number][];
  withheld: { nTargets: number; minRequired: number } | null;
  nTargets: number;
  mae: MetricValue;
  bias: MetricValue;
  wape: MetricValue;
  pinball: MetricValue;
  coverage: Record<string, MetricValue>;
  skill: { value: MetricValue; interval: [number, number] | null; withheld: boolean } | null;
}

export const COVERAGE_LEVELS = ["50", "80", "90", "98"] as const;

export function readBacktest(report: Backtest): BacktestModelRow[] {
  const metrics = obj(report.metrics);
  const comparisons = obj(report.comparisons);
  const availability = obj((report as unknown as Json).availability);
  const rawBaseline = (report as unknown as Json).baseline_id;
  const baseline = typeof rawBaseline === "string" ? rawBaseline : "";
  const models = Array.isArray((report as unknown as Json).models)
    ? ((report as unknown as Json).models as unknown[]).map(String)
    : Object.keys(metrics);
  return models.map((modelId) => {
    const headline = obj(obj(metrics[modelId]).headline);
    const avail = obj(availability[modelId]);
    const pooled = obj(obj(comparisons[modelId]).pooled);
    const interval = Array.isArray(pooled.skill_interval) && pooled.skill_interval.length === 2
      ? ([Number(pooled.skill_interval[0]), Number(pooled.skill_interval[1])] as [number, number])
      : null;
    const coverage: Record<string, MetricValue> = {};
    for (const level of COVERAGE_LEVELS) coverage[level] = metric(obj(headline.coverage)[level]);
    return {
      modelId,
      isBaseline: modelId === baseline,
      foldsScored: Number(avail.folds_scored ?? 0),
      foldsEvaluated: Number(avail.folds_evaluated ?? 0),
      unavailable: Object.entries(obj(avail.unavailable_reasons))
        .map(([k, v]) => [k, Number(v)] as [string, number])
        .sort((a, b) => b[1] - a[1]),
      withheld:
        headline.withheld === true
          ? { nTargets: Number(headline.n_targets ?? 0), minRequired: Number(headline.min_required ?? 0) }
          : null,
      nTargets: Number(headline.n_targets ?? 0),
      mae: metric(headline.mae),
      bias: metric(headline.bias),
      wape: metric(headline.wape),
      pinball: metric(headline.mean_pinball),
      coverage,
      skill:
        modelId === baseline || !Object.keys(pooled).length
          ? null
          : { value: metric(pooled.skill), interval, withheld: pooled.withheld === true },
    };
  });
}

/** Better or worse only when the bootstrap interval excludes zero. */
export function intervalVerdict(interval: [number, number] | null): "better" | "worse" | "no evidence" | null {
  if (!interval) return null;
  if (interval[0] > 0) return "better";
  if (interval[1] < 0) return "worse";
  return "no evidence";
}

export const fixed = (value: string | null, digits = 2): string =>
  value === null ? "—" : Number(value).toFixed(digits);

export const pct = (value: string | null, digits = 1): string =>
  value === null ? "—" : `${(Number(value) * 100).toFixed(digits)}%`;
