/** SYNTHETIC test fixtures for the Forecast Explorer. Typed against the generated API types, so
 * a fixture that drifts from the real response shape fails `tsc`. Test doubles only: the real
 * backend is exercised by the Playwright suite. */
import type { Preview, PreviewDay, PreviewHistoryDay, PreviewRole, PreviewSeries } from "../src/api/types";

export const ORIGIN = "2026-03-01";

export function history(states: readonly (number | "m" | "z" | "c" | "p")[], end = ORIGIN): PreviewHistoryDay[] {
  const out: PreviewHistoryDay[] = [];
  const endMs = Date.parse(`${end}T00:00:00Z`);
  states.forEach((s, i) => {
    const date = new Date(endMs - (states.length - 1 - i) * 86_400_000).toISOString().slice(0, 10);
    if (s === "m") out.push({ date, state: "masked_missing", quantity_base_qty: null, censoring: "no_inventory_evidence", from_coverage: false });
    else if (s === "c") out.push({ date, state: "masked_censored", quantity_base_qty: null, censoring: "possibly_censored", from_coverage: false });
    else if (s === "p") out.push({ date, state: "masked_pre_exposure", quantity_base_qty: null, censoring: "no_inventory_evidence", from_coverage: false });
    else if (s === "z") out.push({ date, state: "usable_zero", quantity_base_qty: "0", censoring: "no_inventory_evidence", from_coverage: true });
    else out.push({ date, state: s > 0 ? "usable_positive" : "usable_zero", quantity_base_qty: String(s), censoring: "no_inventory_evidence", from_coverage: false });
  });
  return out;
}

export function day(step: number, q: readonly number[], origin = ORIGIN): PreviewDay {
  const labels = ["0.01", "0.05", "0.10", "0.25", "0.50", "0.75", "0.90", "0.95", "0.99"];
  const target = new Date(Date.parse(`${origin}T00:00:00Z`) + step * 86_400_000).toISOString().slice(0, 10);
  return {
    target_date: target,
    horizon_step: step,
    median_base_qty: String(q[4]),
    mean_base_qty: `${q[4]}.25`,
    quantiles: Object.fromEntries(labels.map((l, i) => [l, String(q[i])])),
    derivation: {},
  };
}

const FLAG_UNVALIDATED = {
  code: "params_default_unvalidated",
  severity: "caution",
  text: "Model settings are initial defaults. No backtest on identified data supports them yet.",
};

export function role(partial: Partial<PreviewRole> = {}): PreviewRole {
  return {
    role: "primary",
    outcome: "produced",
    requested_model: "seasonal_naive",
    model_id: "seasonal_naive",
    model_version: "1",
    reason_code: null,
    reason_text: null,
    reason_detail: {},
    contributing_conditions: [],
    fallback_chain: [{ model_id: "seasonal_naive", version: "1", status: "selected", reasons: [] }],
    flags: [FLAG_UNVALIDATED],
    degraded: false,
    params: { period_days: 7 },
    forecast: [1, 2, 3].map((h) => day(h, [2, 4, 5, 7, 9, 11, 13, 14, 18])),
    windows: [],
    windows_unavailable_reason: "no_joint_distribution",
    output_sha256: "ab".repeat(32),
    ...partial,
  };
}

export function series(sku: string, partial: Partial<PreviewSeries> = {}): PreviewSeries {
  return {
    product: { id: `id-${sku}`, sku, name: `Synthetic ${sku}`, base_unit: "each", is_discrete: true },
    outcome: "produced",
    reason_code: null,
    reason_text: null,
    data_summary: {
      window_days: 10,
      n_usable: 8,
      n_positive: 7,
      n_zero: 1,
      n_missing: 1,
      n_censored: 1,
      n_pre_exposure: 0,
      series_class: "smooth",
    },
    history: history([8, 9, "m", 7, "z", 10, "c", 11, 9, 12]),
    primary: role(),
    baseline: role({ role: "baseline", model_id: "historical_mean", requested_model: "historical_mean" }),
    provenance: {
      input_sha256: "cd".repeat(32),
      input_format: "fcast-input-v1",
      input_batch_ids: ["11111111-1111-1111-1111-111111111111"],
      series_seed: 42,
      exposure: { start: null, basis: "window_only", policy: "mask", leading_days_masked: 0 },
    },
    ...partial,
  };
}

export const NOT_PRODUCED = (sku: string): PreviewSeries =>
  series(sku, {
    outcome: "not_produced",
    reason_code: "no_demand_observed",
    reason_text:
      "No sales were recorded on any usable day. This is not the same as zero demand, so no forecast is made.",
    history: history([0, 0, 0, 0, "m", 0, 0, 0, 0, 0]),
    primary: role({
      outcome: "not_produced",
      model_id: null,
      model_version: null,
      reason_code: "no_demand_observed",
      reason_text: "No sales were recorded on any usable day.",
      fallback_chain: [],
      forecast: [],
      params: {},
      windows: [],
      windows_unavailable_reason: null,
      output_sha256: null,
    }),
    baseline: null,
  });

export const COMPARISON = {
  evidence_class: "A_statistical_rolling_origin",
  optimistic: true,
  notice: {
    code: "L-E1",
    text: "Statistical rolling-origin evaluation on history as it is known today. These results are optimistic.",
  },
  baseline_id: "historical_mean",
  n_series: 6,
  min_scored_points: 200,
  metrics: {
    seasonal_naive: {
      headline: {
        withheld: false,
        n_targets: 336,
        coverage: {
          "50": { value: "0.520000", null_reason: null, n: 336 },
          "80": { value: "0.830000", null_reason: null, n: 336 },
          "90": { value: "0.910000", null_reason: null, n: 336 },
          "98": { value: "0.990000", null_reason: null, n: 336 },
        },
      },
    },
    historical_mean: { headline: { withheld: true, n_targets: 96, min_required: 200, reason: "too_few_targets" } },
  },
  comparisons: {
    seasonal_naive: {
      pooled: {
        withheld: false,
        n_common_targets: 336,
        n_series: 6,
        skill: { value: "0.312500", null_reason: null, n: 336 },
        skill_interval: [0.21, 0.4],
        flags: ["interval_unreliable_few_series"],
      },
    },
    naive: { pooled: { withheld: true, n_common_targets: 96, n_series: 6 } },
  },
};

export function preview(partial: Partial<Preview> = {}): Preview {
  return {
    persisted: false,
    value_kind: "estimated",
    status: "completed_with_failures",
    data_origin: "live",
    store: { id: "s1", code: "LAGOS-01", name: "Synthetic Lagos", timezone: "Africa/Lagos" },
    origin_date: ORIGIN,
    horizon_days: 3,
    as_of: "2026-03-02T08:00:00Z",
    seed: 0,
    policy: {
      policy_id: "slice_v0",
      version: "1",
      primary_candidates: ["seasonal_naive", "historical_mean"],
      baseline_candidates: ["historical_mean", "naive"],
      comparators: ["historical_mean", "naive"],
    },
    quantile_grid: { id: "q9-v1", levels: ["0.010000"] },
    config_sha256: "ef".repeat(32),
    content_sha256: "0123456789abcdef".repeat(4),
    run_metadata: { code_version: "unknown", lock_sha256: "unknown", platform: {}, flags: ["code_version_unknown"] },
    counts: { requested: 2, produced: 1, not_produced: 1 },
    series: [series("SKU-A"), NOT_PRODUCED("SKU-B")],
    compare: { origins: 4, spacing_days: 7 },
    comparison: COMPARISON,
    comparison_sha256: "98".repeat(32),
    ...partial,
  };
}
