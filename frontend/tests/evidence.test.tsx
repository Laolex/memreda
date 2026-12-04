/* Stored forecast runs, the Overview coverage card and the Evaluation backtest.
   SYNTHETIC test doubles only: every response below is invented for the test. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { Backtest } from "../src/api/types";
import { StoreSelectionProvider } from "../src/auth/store-selection";
import { intervalVerdict, readBacktest } from "../src/lib/backtest";
import { CommandCenter } from "../src/pages/CommandCenter";
import { EvaluationPage } from "../src/pages/Evaluation";
import { RunDetailPage } from "../src/pages/Runs";
import { renderApp, stubFetch, type Routes as StubRoutes } from "./helpers";

const V1 = "/api/v1";
const HEX = (c: string) => c.repeat(64);
const ME = {
  body: {
    subject: "judge@demo.memreda", kind: "human", roles: ["analyst"], auth_method: "demo",
    tenant_id: "t1", tenant_name: "Synthetic Demo Mart", data_origin: "demonstration",
    server_time: "2026-12-04T08:00:00Z",
    ingestion_limits: { max_file_bytes: 1, max_rows: 1, max_columns: 1, max_cell_chars: 1, max_blank_lines: 1 },
  },
};
const STORES = { body: [{ id: "s1", code: "DEMO-LAGOS-02", name: "Synthetic store", timezone: "Africa/Lagos", created_at: "2026-01-01T00:00:00Z" }] };
const HEADER = {
  run_id: "run-1111", store_id: "s1", origin_date: "2026-12-03", horizon_days: 14,
  as_of: "2026-12-04T07:00:00Z", generated_at: "2026-12-04T07:00:01Z", requested_by: "demo-seeder",
  status: "completed_with_failures", policy_id: "slice_v0", policy_version: "1", seed: 0,
  config_sha256: HEX("a"), request_sha256: HEX("b"), content_sha256: HEX("c"), run_sha256: HEX("d"),
  code_version: "abc1234", lock_sha256: HEX("e"), run_flags: [], series_requested: 2,
  series_produced: 1, data_origin: "demonstration", value_kind: "estimated",
};
const SUMMARIES = [
  { forecast_id: "f-1", product_id: "p-1", role: "primary", outcome: "produced", reason_code: null, reason_text: null, model_id: "seasonal_naive", model_version: "1", degraded: false, series_class: "smooth", output_sha256: HEX("f"), points: 1 },
  { forecast_id: "f-2", product_id: "p-1", role: "baseline", outcome: "produced", reason_code: null, reason_text: null, model_id: "historical_mean", model_version: "1", degraded: false, series_class: "smooth", output_sha256: HEX("9"), points: 1 },
  { forecast_id: "f-3", product_id: "p-2", role: "primary", outcome: "not_produced", reason_code: "censored_history", reason_text: "Mostly out of stock.", model_id: null, model_version: null, degraded: false, series_class: "smooth", output_sha256: null, points: 0 },
];
const DETAIL = { ...HEADER, config: { policy: { policy_id: "slice_v0" } }, platform: { python: "3.12" }, series: SUMMARIES };
const QUANTILES = { "0.01": "2", "0.05": "4", "0.10": "5", "0.25": "7", "0.50": "9", "0.75": "11", "0.90": "13", "0.95": "14", "0.99": "18" };
const SERIES = {
  ...SUMMARIES[0], run: HEADER, requested_model: "seasonal_naive", reason_detail: {},
  contributing_conditions: [], fallback_chain: [{ model_id: "seasonal_naive", version: "1", status: "selected", reasons: [] }, { model_id: "historical_mean", version: "1", status: "not_tried", reasons: ["eligible"] }],
  flags: [], model_params: {}, base_unit: "each", is_discrete: true, exposure: null, data_summary: null,
  input_sha256: HEX("1"), input_batch_ids: ["batch-1"], series_seed: 42, value_kind: "estimated",
  forecast: [{ target_date: "2026-12-04", horizon_step: 1, median_base_qty: "9", mean_base_qty: "9.2", quantiles: QUANTILES, distribution_spec: {} }],
  windows: [], windows_unavailable_reason: "no_joint_distribution",
};

function base(extra: StubRoutes = {}): StubRoutes {
  return { [`${V1}/me`]: ME, [`${V1}/stores`]: STORES, ...extra };
}

describe("a stored forecast run", () => {
  function renderRun() {
    return renderApp(
      <StoreSelectionProvider>
        <Routes>
          <Route path="/runs/:runId" element={<RunDetailPage />} />
        </Routes>
      </StoreSelectionProvider>,
      "/runs/run-1111",
    );
  }

  it("shows its hashes, knowledge time and per-product outcomes with reasons", async () => {
    stubFetch(base({ [`${V1}/forecast-runs/run-1111`]: { body: DETAIL } }));
    renderRun();
    expect(await screen.findByText(HEX("d"))).toBeInTheDocument(); // run hash
    expect(screen.getByText(HEX("c"))).toBeInTheDocument(); // content hash
    const table = screen.getByRole("table", { name: "Stored series" });
    expect(within(table).getByText("censored_history")).toBeInTheDocument();
    expect(within(table).getAllByText("forecast")).toHaveLength(2);
  });

  it("opens a series with its model chain and every quantile interval", async () => {
    stubFetch(base({ [`${V1}/forecast-runs/run-1111`]: { body: DETAIL }, [`${V1}/forecast-series/f-1`]: { body: SERIES } }));
    renderRun();
    const table = await screen.findByRole("table", { name: "Stored series" });
    await userEvent.click(within(table).getAllByRole("button", { name: "Inspect" })[0] as HTMLElement);
    const chain = await screen.findByRole("table", { name: "Model chain" });
    expect(within(chain).getByText("selected")).toBeInTheDocument();
    expect(within(chain).getByText("not tried")).toBeInTheDocument();
    const points = screen.getByRole("table", { name: /Stored forecast, in each/ });
    const cells = within(within(points).getAllByRole("row")[1] as HTMLElement).getAllByRole("cell").map((c) => c.textContent);
    expect(cells).toEqual(["2026-12-04", "9", "7–11", "5–13", "4–14", "2–18", "9.2"]);
  });

  it("reports a verification mismatch with the first differing field", async () => {
    stubFetch(base({
      [`${V1}/forecast-runs/run-1111`]: { body: DETAIL },
      [`${V1}/forecast-runs/run-1111/verify`]: { body: {
        run_id: "run-1111", result: "mismatch", as_of: HEADER.as_of, verified_at: "2026-12-04T09:00:00Z",
        platform_differs: false, series_compared: 3, relative_tolerance: "0.000001",
        first_difference: { field: "run_sha256", stored: HEX("d"), recomputed: HEX("0") },
      } },
    }));
    renderRun();
    await userEvent.click(await screen.findByRole("button", { name: "Verify this run" }));
    const result = await screen.findByTestId("verify-result");
    expect(result).toHaveTextContent("Mismatch");
    expect(result).toHaveTextContent("run_sha256");
  });
});

describe("the Overview", () => {
  it("shows forecast coverage from the latest stored run, with refusal reasons", async () => {
    stubFetch(base({
      [`${V1}/catalog/summary`]: { body: { products: 32, aliases: 19, unit_conversions: 5, suppliers: 3, supplier_terms: 7 } },
      [`${V1}/catalog/findings`]: { body: [] },
      [`${V1}/import-batches`]: { body: { items: [], next_cursor: null } },
      [`${V1}/ingestion/unresolved-references`]: { body: [] },
      [`${V1}/data-quality`]: { body: { window_from: "2026-06-01", window_to: "2026-12-03", as_of: HEADER.as_of, totals: { observed_days: 6, observed_zero_days: 2, missing_days: 2 }, limitations: [] } },
      [`${V1}/forecast-runs`]: { body: { items: [HEADER], next_cursor: null } },
      [`${V1}/forecast-runs/run-1111`]: { body: DETAIL },
    }));
    renderApp(<StoreSelectionProvider><CommandCenter /></StoreSelectionProvider>);
    expect(await screen.findByText("1/2")).toBeInTheDocument(); // latest run tile
    const known = screen.getByText("Product-days known").closest(".tile");
    await waitFor(() => {
      expect(known).toHaveTextContent("80 %"); // 8 of 10 product-days known
    });
    expect(known).toHaveTextContent("8 of 10");
    const card = await screen.findByRole("region", { name: "Forecast coverage (latest stored run)" });
    expect(await within(card).findByText("censored_history")).toBeInTheDocument();
  });
});

const BACKTEST = {
  persisted: false, value_kind: "estimated", evidence_class: "A_statistical_rolling_origin", optimistic: true,
  notice: { code: "L-E1", text: "Statistical rolling-origin evaluation on history as it is known today." },
  data_origin: "demonstration", as_of: HEADER.as_of, origins: ["2026-10-01", "2026-11-19"],
  pre_exposure_policy: "mask", config_sha256: HEX("a"), origins_excluded: {}, origin_knowledge: [],
  models: ["seasonal_naive", "historical_mean", "naive"], baseline_id: "historical_mean",
  availability: {
    seasonal_naive: { folds_evaluated: 69, folds_scored: 66, unavailable_reasons: { "gate:censored_history": 8 } },
    historical_mean: { folds_evaluated: 69, folds_scored: 69, unavailable_reasons: {} },
    naive: { folds_evaluated: 69, folds_scored: 12, unavailable_reasons: {} },
  },
  metrics: {
    seasonal_naive: { headline: { withheld: false, n_targets: 849, mae: { value: "2.574661", n: 849 }, bias: { value: "0.321200", n: 849 }, wape: { value: "0.319975", n: 849 }, mean_pinball: { value: "0.641257", n: 849 }, coverage: { "50": { value: "0.55", n: 849 }, "80": { value: "0.83", n: 849 }, "90": { value: "0.91", n: 849 }, "98": { value: "0.97", n: 849 } } } },
    historical_mean: { headline: { withheld: false, n_targets: 891, mae: { value: "3.309692", n: 891 }, bias: { value: "-0.146227", n: 891 }, wape: { value: "0.420470", n: 891 }, mean_pinball: { value: "0.791900", n: 891 }, coverage: { "80": { value: "0.859708", n: 891 } } } },
    naive: { headline: { withheld: true, n_targets: 96, min_required: 200, reason: "too_few_targets" } },
  },
  comparisons: {
    seasonal_naive: { pooled: { withheld: false, skill: { value: "0.214156", n: 849 }, skill_interval: [-0.166842, 0.592787] } },
    naive: { pooled: { withheld: true, skill: { value: null, null_reason: "too_few_targets", n: 96 }, skill_interval: null } },
  },
} as unknown as Backtest;

describe("the backtest reader", () => {
  it("keeps the baseline as reference, withheld groups withheld, and verdicts honest", () => {
    const rows = readBacktest(BACKTEST);
    expect(rows.map((r) => r.modelId)).toEqual(["seasonal_naive", "historical_mean", "naive"]);
    expect(rows[1]?.isBaseline).toBe(true);
    expect(rows[1]?.skill).toBeNull();
    expect(rows[2]?.withheld).toEqual({ nTargets: 96, minRequired: 200 });
    expect(intervalVerdict(rows[0]?.skill?.interval ?? null)).toBe("no evidence"); // interval spans 0
  });
});

describe("the Evaluation Laboratory", () => {
  it("runs a backtest on the selected store and labels it optimistic and not stored", async () => {
    const { impl } = stubFetch(base({
      [`${V1}/products`]: { body: [{ id: "p-1", sku: "DEMO-FC-SMOOTH", name: "Synthetic", base_unit: "each", created_at: "2026-01-01T00:00:00Z" }] },
      [`${V1}/backtests`]: { body: BACKTEST },
    }));
    renderApp(<StoreSelectionProvider><EvaluationPage /></StoreSelectionProvider>, "/evaluation");
    expect(screen.getAllByText("Evidence class A · optimistic").length).toBeGreaterThan(0);
    expect(screen.getByText("SYNTHETIC DATA")).toBeInTheDocument();
    expect(screen.getByText(/No real retailer's data has been evaluated/)).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Run backtest" }));
    const result = await screen.findByTestId("backtest-result");
    expect(result).toHaveTextContent("Statistical rolling-origin evaluation");
    const table = within(result).getByRole("table", { name: "Backtest by model" });
    expect(within(table).getByText("no evidence")).toBeInTheDocument();
    expect(within(table).getByText("reference")).toBeInTheDocument();
    expect(within(table).getByText("Withheld")).toBeInTheDocument();
    await waitFor(() => {
      const call = impl.mock.calls.find((c) => typeof c[0] === "string" && c[0].includes("/backtests"));
      expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({ store_id: "s1", product_ids: ["p-1"], evidence_class: "A", n_origins: 8 });
    });
  });
});
