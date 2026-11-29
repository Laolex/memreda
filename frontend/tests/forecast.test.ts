import { describe, expect, it } from "vitest";
import {
  addDays,
  asPercent,
  buildChart,
  dayDiff,
  defaultOrigin,
  formatMean,
  maxOriginsFor,
  readComparison,
  sortFlags,
} from "../src/lib/forecast";
import { COMPARISON, ORIGIN, day, history } from "./forecast-fixtures";

describe("request defaults and limits", () => {
  it("defaults the origin to the day before the store's local date", () => {
    // 22:00 UTC is 23:00 in Lagos (UTC+1): still 1 March there, so the origin is 28 February
    expect(defaultOrigin("2026-03-01T22:00:00Z", "Africa/Lagos")).toBe("2026-02-28");
    // 23:30 UTC is already 2 March in Lagos
    expect(defaultOrigin("2026-03-01T23:30:00Z", "Africa/Lagos")).toBe("2026-03-01");
    expect(defaultOrigin("2026-03-01T23:30:00Z", "UTC")).toBe("2026-02-28");
  });

  it("caps comparison origins so products x origins stays within 80", () => {
    expect(maxOriginsFor(0)).toBe(8);
    expect(maxOriginsFor(1)).toBe(8);
    expect(maxOriginsFor(10)).toBe(8);
    expect(maxOriginsFor(11)).toBe(7);
    expect(maxOriginsFor(20)).toBe(4);
    for (let n = 1; n <= 20; n++) expect(n * maxOriginsFor(n)).toBeLessThanOrEqual(80);
  });

  it("does date arithmetic on calendar days across month and year ends", () => {
    expect(addDays("2026-02-28", 1)).toBe("2026-03-01");
    expect(addDays("2025-12-31", 1)).toBe("2026-01-01");
    expect(addDays("2024-02-28", 1)).toBe("2024-02-29");
    expect(dayDiff("2026-01-01", "2026-03-01")).toBe(59);
  });
});

describe("chart geometry never draws an unknown day as a value", () => {
  const hist = history([8, 9, "m", 7, "z", 10, "c", 11, "p", 12]);
  const forecast = [1, 2, 3].map((h) => day(h, [2, 4, 5, 7, 9, 11, 13, 14, 18]));
  const g = buildChart({ history: hist, forecast, discrete: true });

  it("plots only usable days and breaks the history line at every masked day", () => {
    expect(g.points.map((p) => p.date)).toEqual(
      hist.filter((h) => h.state.startsWith("usable")).map((h) => h.date),
    );
    expect(g.historySegments).toHaveLength(4); // [8,9] | [7,z,10] | [11] | [12]
    expect(g.historySegments.map((s) => (s.match(/[ML]/g) ?? []).length)).toEqual([2, 3, 1, 1]);
  });

  it("gives every masked day its own mark and never a y value", () => {
    expect(g.marks.map((m) => m.kind)).toEqual(["missing", "censored", "pre_exposure"]);
    const masked = new Set(g.marks.map((m) => m.date));
    expect(g.points.some((p) => masked.has(p.date))).toBe(false);
    expect(g.marks[0]?.label).toContain("unknown (missing), not zero");
  });

  it("marks a zero from a coverage claim differently from a zero row", () => {
    const zero = g.points.find((p) => p.kind === "zero_claimed");
    expect(zero?.date).toBe(hist[4]?.date);
    expect(zero?.y).toBeCloseTo(g.plot.bottom); // a true zero sits on the axis
    expect(zero?.label).toContain("file claimed every sale");
  });

  it("draws the bands nested and the median inside them, starting the day after the origin", () => {
    expect(g.bands.map((b) => b.nominal)).toEqual(["98", "90", "80", "50"]);
    for (const b of g.bands) expect(b.path.startsWith("M")).toBe(true);
    expect(g.median.startsWith("M")).toBe(true);
    expect(g.median.match(/[ML]/g)).toHaveLength(3);
    expect(g.originX).toBeLessThan(Number(/M([\d.]+)/.exec(g.median)?.[1]));
    expect(g.yMax).toBeGreaterThanOrEqual(18); // the 99% quantile fits on the chart
  });

  it("uses whole-number ticks for products sold in whole units", () => {
    expect(g.yTicks.every((t) => /^\d+$/.test(t.label))).toBe(true);
    const tiny = buildChart({ history: history([0.4, 0.2]), forecast: [], discrete: false });
    expect(tiny.yTicks.some((t) => t.label.includes("."))).toBe(true);
  });

  it("draws history alone when nothing is forecast, with empty forecast paths", () => {
    const only = buildChart({ history: hist, forecast: [], discrete: true });
    expect(only.median).toBe("");
    expect(only.bands.every((b) => b.path === "")).toBe(true);
    expect(only.points).toHaveLength(7);
  });

  it("draws the baseline median only when asked", () => {
    expect(g.baselineMedian).toBeNull();
    const withBase = buildChart({ history: hist, forecast, baseline: forecast, discrete: true });
    expect(withBase.baselineMedian).toBe(withBase.median);
  });
});

describe("reading the class A comparison", () => {
  it("reads labels, skill, interval and withheld groups", () => {
    const view = readComparison(COMPARISON);
    expect(view?.evidenceClass).toBe("A_statistical_rolling_origin");
    expect(view?.optimistic).toBe(true);
    expect(view?.notice.code).toBe("L-E1");
    expect(view?.comparisons.map((c) => c.modelId)).toEqual(["naive", "seasonal_naive"]);
    const sn = view?.comparisons.find((c) => c.modelId === "seasonal_naive")?.pooled;
    expect(sn).toEqual({
      withheld: false,
      skill: "0.312500",
      nullReason: null,
      interval: [0.21, 0.4],
      nCommon: 336,
      nSeries: 6,
      flags: ["interval_unreliable_few_series"],
    });
    const naive = view?.comparisons.find((c) => c.modelId === "naive")?.pooled;
    expect(naive).toEqual({ withheld: true, n: 96, needed: 200 });
    expect(view?.coverage.historical_mean).toEqual({ withheld: true, n: 96, needed: 200 });
    expect(view?.coverage.seasonal_naive).toEqual({
      withheld: false,
      n: 336,
      coverage: { "50": "0.520000", "80": "0.830000", "90": "0.910000", "98": "0.990000" },
    });
  });

  it("returns null rather than inventing a comparison", () => {
    expect(readComparison(null)).toBeNull();
    expect(readComparison("nope")).toBeNull();
    expect(readComparison({ evidence_class: "A" })).toBeNull(); // no notice, no baseline
    expect(readComparison({ ...COMPARISON, notice: undefined })).toBeNull();
  });

  it("keeps an undefined skill undefined", () => {
    const raw = {
      ...COMPARISON,
      comparisons: {
        m: { pooled: { withheld: false, n_common_targets: 300, skill: { value: null, null_reason: "zero_baseline_loss" } } },
      },
    };
    const pooled = readComparison(raw)?.comparisons[0]?.pooled;
    expect(pooled).toMatchObject({ withheld: false, skill: null, nullReason: "zero_baseline_loss", interval: null });
  });

  it("formats exact ratios as percentages without inventing values", () => {
    expect(asPercent("0.312500")).toBe("31.3%");
    expect(asPercent(null)).toBeNull();
    expect(asPercent("x")).toBeNull();
  });
});

describe("flags", () => {
  it("orders degraded before caution before info, then by code", () => {
    const sorted = sortFlags([
      { code: "b", severity: "info" },
      { code: "z", severity: "degraded" },
      { code: "a", severity: "caution" },
      { code: "a", severity: "degraded" },
    ]);
    expect(sorted.map((f) => `${f.severity}:${f.code}`)).toEqual([
      "degraded:a",
      "degraded:z",
      "caution:a",
      "info:b",
    ]);
  });
});

it("fixture origin is the documented synthetic date", () => {
  expect(ORIGIN).toBe("2026-03-01");
});

it("shows the mean to two decimals and never invents a number", () => {
  expect(formatMean("14.99422")).toBe("14.99");
  expect(formatMean("9.25")).toBe("9.25");
  expect(formatMean("7")).toBe("7.00");
  expect(formatMean("not a number")).toBe("not a number");
});
