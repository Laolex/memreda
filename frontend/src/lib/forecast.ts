/** Pure helpers for the Forecast Explorer: default origin, request limits, flag ordering, chart
 * geometry and a defensive reader for the class A comparison (which arrives as open JSON).
 *
 * Display rules (design 10.2) enforced here:
 * - a masked day (missing, censored, pre-exposure) is never drawn as a value: the history line
 *   breaks there and the day gets its own marker;
 * - a forecast is drawn as bands from its quantiles plus the median, never as a bare line;
 * - nothing is summed across days (baselines define no joint distribution).
 * Chart geometry uses JavaScript numbers for drawing only. Every number shown as text comes
 * from the exact decimal strings in the response. */
import type { PreviewDay, PreviewHistoryDay } from "../api/types";

// ---------------------------------------------------------------- request defaults and limits
export const MAX_PREVIEW_PRODUCTS = 20;
export const MAX_COMPARE_ORIGINS = 8;
export const MAX_COMPARE_FOLDS = 80; // products x comparison origins (server limit, task 6)

/** The latest origin the server accepts: the day before the store's current local date. */
export function defaultOrigin(serverTimeIso: string, timezone: string): string {
  const local = new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(serverTimeIso)); // en-CA formats as YYYY-MM-DD
  return addDays(local, -1);
}

export function addDays(isoDate: string, days: number): string {
  const [y, m, d] = isoDate.split("-").map(Number);
  const t = Date.UTC(y ?? 1970, (m ?? 1) - 1, d ?? 1) + days * 86_400_000;
  return new Date(t).toISOString().slice(0, 10);
}

/** How many comparison origins the server will accept for this many products. */
export function maxOriginsFor(products: number): number {
  if (products <= 0) return MAX_COMPARE_ORIGINS;
  return Math.max(0, Math.min(MAX_COMPARE_ORIGINS, Math.floor(MAX_COMPARE_FOLDS / products)));
}

// ---------------------------------------------------------------- intervals and flags
export const INTERVALS = [
  { nominal: "98", lo: "0.01", hi: "0.99" },
  { nominal: "90", lo: "0.05", hi: "0.95" },
  { nominal: "80", lo: "0.10", hi: "0.90" },
  { nominal: "50", lo: "0.25", hi: "0.75" },
] as const;

export function interval(day: PreviewDay, lo: string, hi: string): string {
  return `${day.quantiles[lo] ?? "?"}–${day.quantiles[hi] ?? "?"}`;
}

const SEVERITY_ORDER: Record<string, number> = { degraded: 0, caution: 1, info: 2 };

export function sortFlags<T extends { severity: string; code: string }>(flags: readonly T[]): T[] {
  return [...flags].sort(
    (a, b) =>
      (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9) ||
      a.code.localeCompare(b.code),
  );
}

export const STATE_LABEL: Record<string, string> = {
  usable_positive: "sold",
  usable_zero: "zero sales",
  masked_missing: "unknown (missing), not zero",
  masked_censored: "zero stock counted: left out, sales understate demand",
  masked_pre_exposure: "before the first recorded sale or stock: left out",
};

export function describeDay(day: PreviewHistoryDay): string {
  const label = STATE_LABEL[day.state] ?? day.state;
  if (day.state === "usable_positive") return `${day.date}: ${day.quantity_base_qty ?? "?"} sold`;
  if (day.state === "usable_zero") {
    return `${day.date}: 0 sold${day.from_coverage ? " (file claimed every sale that day)" : ""}`;
  }
  return `${day.date}: ${label}`;
}

// ---------------------------------------------------------------- chart geometry
export interface ChartPoint {
  x: number;
  y: number;
  date: string;
  kind: "sold" | "zero" | "zero_claimed";
  label: string;
}

export interface ChartMark {
  x: number;
  date: string;
  kind: "missing" | "censored" | "pre_exposure";
  label: string;
}

export interface ChartBand {
  nominal: string;
  path: string;
}

export interface ChartGeometry {
  width: number;
  height: number;
  plot: { left: number; right: number; top: number; bottom: number };
  historySegments: string[];
  points: ChartPoint[];
  marks: ChartMark[];
  bands: ChartBand[];
  median: string;
  baselineMedian: string | null;
  originX: number;
  yTicks: { y: number; label: string }[];
  xTicks: { x: number; label: string }[];
  yMax: number;
}

const toNumber = (value: string | null | undefined): number | null =>
  value === null || value === undefined ? null : Number(value);

function niceStep(range: number, discrete: boolean, target = 5): number {
  if (range <= 0) return 1;
  const raw = range / target;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? 10 * power;
  return discrete ? Math.max(1, Math.round(step)) : step;
}

function formatTick(value: number, discrete: boolean): string {
  if (discrete) return String(Math.round(value));
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

export function buildChart(input: {
  history: readonly PreviewHistoryDay[];
  forecast: readonly PreviewDay[];
  baseline?: readonly PreviewDay[] | null;
  discrete: boolean;
  width?: number;
  height?: number;
}): ChartGeometry {
  const width = input.width ?? 860;
  const height = input.height ?? 280;
  const plot = { left: 48, right: width - 12, top: 12, bottom: height - 32 };
  const dates = [...input.history.map((h) => h.date), ...input.forecast.map((f) => f.target_date)];
  const first = dates[0] ?? "1970-01-01";
  const last = dates[dates.length - 1] ?? first;
  const span = Math.max(1, dayDiff(first, last));
  const xOf = (date: string) =>
    plot.left + ((plot.right - plot.left) * dayDiff(first, date)) / span;

  const values: number[] = [];
  for (const h of input.history) {
    const v = toNumber(h.quantity_base_qty);
    if (v !== null) values.push(v);
  }
  for (const f of [...input.forecast, ...(input.baseline ?? [])]) {
    const top = toNumber(f.quantiles["0.99"]);
    if (top !== null) values.push(top);
  }
  const rawMax = Math.max(1, ...values);
  const step = niceStep(rawMax, input.discrete);
  const yMax = Math.ceil(rawMax / step) * step;
  const yOf = (v: number) => plot.bottom - ((plot.bottom - plot.top) * v) / yMax;

  // history: a line that breaks at every masked day; masked days are marks, never values
  const historySegments: string[] = [];
  const points: ChartPoint[] = [];
  const marks: ChartMark[] = [];
  let current: string[] = [];
  const flush = () => {
    if (current.length) historySegments.push(current.join(" "));
    current = [];
  };
  for (const h of input.history) {
    const v = toNumber(h.quantity_base_qty);
    const usable = h.state === "usable_positive" || h.state === "usable_zero";
    if (!usable || v === null) {
      flush();
      const kind =
        h.state === "masked_censored"
          ? "censored"
          : h.state === "masked_pre_exposure"
            ? "pre_exposure"
            : "missing";
      marks.push({ x: xOf(h.date), date: h.date, kind, label: describeDay(h) });
      continue;
    }
    const x = xOf(h.date);
    const y = yOf(v);
    current.push(`${current.length ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`);
    points.push({
      x,
      y,
      date: h.date,
      kind: h.state === "usable_positive" ? "sold" : h.from_coverage ? "zero_claimed" : "zero",
      label: describeDay(h),
    });
  }
  flush();

  // forecast: one closed band per interval, outermost first, then the median
  const bandPath = (days: readonly PreviewDay[], lo: string, hi: string) => {
    const upper = days.map((d) => `${xOf(d.target_date).toFixed(1)},${yOf(Number(d.quantiles[hi])).toFixed(1)}`);
    const lower = days
      .map((d) => `${xOf(d.target_date).toFixed(1)},${yOf(Number(d.quantiles[lo])).toFixed(1)}`)
      .reverse();
    return upper.length ? `M${upper.join(" L")} L${lower.join(" L")} Z` : "";
  };
  const linePath = (days: readonly PreviewDay[]) =>
    days
      .map(
        (d, i) =>
          `${i ? "L" : "M"}${xOf(d.target_date).toFixed(1)},${yOf(Number(d.median_base_qty)).toFixed(1)}`,
      )
      .join(" ");

  const bands = INTERVALS.map((b) => ({ nominal: b.nominal, path: bandPath(input.forecast, b.lo, b.hi) }));
  const lastHistory = input.history[input.history.length - 1]?.date ?? first;
  const yTicks: { y: number; label: string }[] = [];
  for (let v = 0; v <= yMax + 1e-9; v += step) yTicks.push({ y: yOf(v), label: formatTick(v, input.discrete) });
  const xTicks: { x: number; label: string }[] = [];
  const every = Math.max(1, Math.ceil(span / 8));
  for (let i = 0; i <= span; i += every) {
    const date = addDays(first, i);
    xTicks.push({ x: xOf(date), label: date.slice(5) });
  }
  return {
    width,
    height,
    plot,
    historySegments,
    points,
    marks,
    bands,
    median: linePath(input.forecast),
    baselineMedian: input.baseline?.length ? linePath(input.baseline) : null,
    originX: xOf(lastHistory),
    yTicks,
    xTicks,
    yMax,
  };
}

export function dayDiff(a: string, b: string): number {
  const ms = (s: string) => {
    const [y, m, d] = s.split("-").map(Number);
    return Date.UTC(y ?? 1970, (m ?? 1) - 1, d ?? 1);
  };
  return Math.round((ms(b) - ms(a)) / 86_400_000);
}

// ---------------------------------------------------------------- the class A comparison
export type Withheld = { withheld: true; n: number; needed: number };

export type SkillView =
  | Withheld
  | {
      withheld: false;
      skill: string | null;
      nullReason: string | null;
      interval: [number, number] | null;
      nCommon: number;
      nSeries: number;
      flags: string[];
    };

export type CoverageView = Withheld | { withheld: false; n: number; coverage: Record<string, string | null> };

export interface ModelComparison {
  modelId: string;
  pooled: SkillView | null;
}

export interface ComparisonView {
  evidenceClass: string;
  optimistic: boolean;
  notice: { code: string; text: string };
  baselineId: string;
  nSeries: number;
  minPoints: number;
  comparisons: ModelComparison[];
  coverage: Record<string, CoverageView>;
}

const obj = (v: unknown): Record<string, unknown> | null =>
  typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" ? v : null);

function readWithheld(block: Record<string, unknown>): Withheld | null {
  if (block.withheld !== true) return null;
  const needed = num(block.min_required) ?? num(block.n_needed) ?? 0;
  const n = num(block.n_targets) ?? num(block.n_common_targets) ?? 0;
  return { withheld: true, n, needed };
}

function readSkill(raw: unknown, minPoints: number): SkillView | null {
  const c = obj(raw);
  if (!c) return null;
  if (c.withheld === true) {
    return { withheld: true, n: num(c.n_common_targets) ?? 0, needed: minPoints };
  }
  const skill = obj(c.skill);
  const iv = Array.isArray(c.skill_interval) ? c.skill_interval : null;
  const interval: [number, number] | null =
    iv && typeof iv[0] === "number" && typeof iv[1] === "number" ? [iv[0], iv[1]] : null;
  return {
    withheld: false,
    skill: str(skill?.value),
    nullReason: str(skill?.null_reason),
    interval,
    nCommon: num(c.n_common_targets) ?? 0,
    nSeries: num(c.n_series) ?? 0,
    flags: Array.isArray(c.flags) ? c.flags.filter((f): f is string => typeof f === "string") : [],
  };
}

function readCoverage(raw: unknown): CoverageView | null {
  const report = obj(raw);
  const headline = obj(report?.headline);
  if (!headline) return null;
  const withheld = readWithheld(headline);
  if (withheld) return withheld;
  const coverage: Record<string, string | null> = {};
  const cov = obj(headline.coverage) ?? {};
  for (const nominal of ["50", "80", "90", "98"]) coverage[nominal] = str(obj(cov[nominal])?.value);
  return { withheld: false, n: num(headline.n_targets) ?? 0, coverage };
}

/** Reads the comparison block. Returns null (never invented values) when it is absent or not a
 * class A report this version understands. */
export function readComparison(raw: unknown): ComparisonView | null {
  const c = obj(raw);
  if (!c) return null;
  const evidenceClass = str(c.evidence_class);
  const notice = obj(c.notice);
  const baselineId = str(c.baseline_id);
  if (!evidenceClass || !notice || !baselineId) return null;
  const minPoints = num(c.min_scored_points) ?? 0;
  const byModel = obj(c.comparisons) ?? {};
  const metrics = obj(c.metrics) ?? {};
  const comparisons: ModelComparison[] = Object.keys(byModel)
    .sort()
    .map((modelId) => ({ modelId, pooled: readSkill(obj(byModel[modelId])?.pooled, minPoints) }));
  const coverage: Record<string, CoverageView> = {};
  for (const modelId of Object.keys(metrics).sort()) {
    const view = readCoverage(metrics[modelId]);
    if (view) coverage[modelId] = view;
  }
  return {
    evidenceClass,
    optimistic: c.optimistic === true,
    notice: { code: str(notice.code) ?? "", text: str(notice.text) ?? "" },
    baselineId,
    nSeries: num(c.n_series) ?? 0,
    minPoints,
    comparisons,
    coverage,
  };
}

/** "12.3%" from an exact ratio string such as "0.123456". */
export function asPercent(ratio: string | null, digits = 1): string | null {
  if (ratio === null) return null;
  const n = Number(ratio);
  return Number.isFinite(n) ? `${(n * 100).toFixed(digits)}%` : null;
}

/** The mean to two decimals for reading; the exact value stays available as a tooltip. */
export function formatMean(exact: string): string {
  const n = Number(exact);
  return Number.isFinite(n) ? n.toFixed(2) : exact;
}
