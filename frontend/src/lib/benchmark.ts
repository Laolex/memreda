/** Reads the task 17 benchmark report (docs/reports/oracle-benchmark-synthetic.json, copied to
 * src/data and kept identical by tests/benchmark.test.ts). Synthetic data only. */
import report from "../data/oracle-benchmark-synthetic.json";

export interface CoverageCell {
  interval: string;
  rate: number;
  verdict: string;
}

export interface BenchmarkModelRow {
  modelId: string;
  foldsScored: number;
  folds: number;
  /** The most frequent reason a fold was not scored, with its count. */
  mainUnavailable: { reason: string; count: number } | null;
  lossVsOracle: number | null;
  wape: number | null;
  coverage: CoverageCell[];
  /** Skill against historical_mean; null for the reference itself or when not computable. */
  skill: { value: number; interval: [number, number] | null } | null;
  skillNullReason: string | null;
  isReference: boolean;
}

export interface BenchmarkRegime {
  regime: string;
  description: string;
  series: number;
  datasetSha256: string;
  models: BenchmarkModelRow[];
}

export interface BenchmarkMeta {
  data: string;
  codeVersion: string;
  seed: number;
  seriesPerRegime: number;
  horizonDays: number;
  origins: number;
  reference: string;
  policyInProduction: string;
}

type Json = Record<string, unknown>;
const obj = (v: unknown): Json => (v && typeof v === "object" ? (v as Json) : {});
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const str = (v: unknown): string => (typeof v === "string" ? v : "");

function readModel(modelId: string, raw: unknown, reference: string): BenchmarkModelRow {
  const m = obj(raw);
  const unavailable = Object.entries(obj(m.unavailable))
    .map(([reason, count]) => ({ reason, count: num(count) ?? 0 }))
    .sort((a, b) => b.count - a.count);
  const vs = obj(m.vs_historical_mean);
  const skillValue = obj(vs.skill).value;
  const parsed = typeof skillValue === "string" ? Number(skillValue) : null;
  const ivl = Array.isArray(vs.skill_interval) ? vs.skill_interval : null;
  const interval =
    ivl && ivl.length === 2 && num(ivl[0]) !== null && num(ivl[1]) !== null
      ? ([num(ivl[0]) as number, num(ivl[1]) as number] as [number, number])
      : null;
  const calibration = Array.isArray(m.calibration) ? m.calibration : [];
  return {
    modelId,
    foldsScored: num(m.folds_scored) ?? 0,
    folds: num(m.folds) ?? 0,
    mainUnavailable: unavailable[0] ?? null,
    lossVsOracle: num(m.loss_vs_oracle),
    wape: num(m.wape),
    coverage: calibration.map((c) => {
      const cell = obj(c);
      return { interval: str(cell.interval), rate: num(cell.rate) ?? Number.NaN, verdict: str(cell.verdict) };
    }),
    skill: parsed !== null && Number.isFinite(parsed) ? { value: parsed, interval } : null,
    skillNullReason: modelId === reference ? null : str(obj(vs.skill).null_reason) || null,
    isReference: modelId === reference,
  };
}

export function readBenchmark(raw: unknown = report): { meta: BenchmarkMeta; regimes: BenchmarkRegime[] } {
  const root = obj(raw);
  const meta = obj(root.meta);
  const reference = str(meta.comparison_reference) || "historical_mean";
  const order = Array.isArray(meta.models) ? meta.models.map(str) : [];
  const regimes = (Array.isArray(root.regimes) ? root.regimes : []).map((r) => {
    const reg = obj(r);
    const models = obj(reg.models);
    const ids = order.length ? order.filter((id) => id in models) : Object.keys(models);
    return {
      regime: str(reg.regime),
      description: str(reg.description),
      series: num(reg.series) ?? 0,
      datasetSha256: str(reg.dataset_sha256),
      models: ids.map((id) => readModel(id, models[id], reference)),
    };
  });
  return {
    meta: {
      data: str(meta.data),
      codeVersion: str(meta.code_version),
      seed: num(meta.seed) ?? 0,
      seriesPerRegime: num(meta.series_per_regime) ?? 0,
      horizonDays: num(meta.horizon_days) ?? 0,
      origins: Array.isArray(meta.origins) ? meta.origins.length : 0,
      reference,
      policyInProduction: str(meta.policy_in_production),
    },
    regimes,
  };
}

/** "better", "worse" or "no evidence": whether the 95% interval excludes 0. */
export function skillVerdict(skill: BenchmarkModelRow["skill"]): "better" | "worse" | "no evidence" | null {
  if (!skill?.interval) return null;
  const [lo, hi] = skill.interval;
  if (lo > 0) return "better";
  if (hi < 0) return "worse";
  return "no evidence";
}

export const signed = (x: number, digits = 3): string => `${x >= 0 ? "+" : "−"}${Math.abs(x).toFixed(digits)}`;
