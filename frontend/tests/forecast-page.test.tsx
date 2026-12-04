import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { StoreSelectionProvider } from "../src/auth/store-selection";
import { ForecastPage } from "../src/pages/Forecast";
import { NOT_PRODUCED, preview, series } from "./forecast-fixtures";
import { problem, renderApp, stubFetch, type Routes } from "./helpers";

const V1 = "/api/v1";

const ME = (origin: "live" | "demonstration" = "live") => ({
  body: {
    subject: "analyst@synthetic.test",
    kind: "human",
    roles: ["analyst"],
    auth_method: "dev-token",
    tenant_id: "t1",
    tenant_name: "Synthetic tenant",
    data_origin: origin,
    server_time: "2026-03-02T08:00:00Z",
    ingestion_limits: { max_file_bytes: 1, max_rows: 1, max_columns: 1, max_cell_chars: 1, max_blank_lines: 1 },
  },
});

const PRODUCTS = {
  body: [
    { id: "id-SKU-A", sku: "SKU-A", name: "Synthetic SKU-A", base_unit: "each", created_at: "2026-01-01T00:00:00Z" },
    { id: "id-SKU-B", sku: "SKU-B", name: "Synthetic SKU-B", base_unit: "each", created_at: "2026-01-01T00:00:00Z" },
  ],
};

function routes(extra: Routes = {}): Routes {
  return {
    [`${V1}/me`]: ME(),
    [`${V1}/stores`]: {
      body: [{ id: "s1", code: "LAGOS-01", name: "Synthetic Lagos", timezone: "Africa/Lagos", created_at: "2026-01-01T00:00:00Z" }],
    },
    [`${V1}/products`]: PRODUCTS,
    [`${V1}/forecast-previews`]: { body: preview() },
    [`${V1}/data-quality`]: { body: { window_from: "2025-12-01", window_to: "2026-03-01" } },
    ...extra,
  };
}

/** The JSON body of the first preview request the page sent. */
function previewBody(impl: ReturnType<typeof stubFetch>["impl"]): Record<string, unknown> {
  const call = impl.mock.calls.find((c) => typeof c[0] === "string" && c[0].includes("forecast-previews"));
  const body = call?.[1]?.body;
  if (typeof body !== "string") throw new Error("no preview request was sent");
  return JSON.parse(body) as Record<string, unknown>;
}

function renderPage() {
  return renderApp(
    <StoreSelectionProvider>
      <ForecastPage />
    </StoreSelectionProvider>,
  );
}

async function computeFor(skus: string[]) {
  for (const sku of skus) {
    await userEvent.click(await screen.findByRole("checkbox", { name: new RegExp(sku) }));
  }
  await userEvent.click(screen.getByRole("button", { name: "Compute forecast" }));
  return screen.findByRole("region", { name: "Forecast result" });
}

describe("the forecast request", () => {
  it("defaults the origin to the store's yesterday and sends exactly what was chosen", async () => {
    const { impl } = stubFetch(routes());
    renderPage();
    expect(await screen.findByLabelText(/Forecast origin/)).toHaveValue("2026-03-01");
    await computeFor(["SKU-A", "SKU-B"]);
    expect(previewBody(impl)).toMatchObject({
      store_id: "s1",
      product_ids: ["id-SKU-A", "id-SKU-B"],
      origin_date: "2026-03-01",
      horizon_days: 14,
      history_days: 56,
      compare: { origins: 4, spacing_days: 7 },
    });
  });

  it("offers the latest data date when the store's data ends before the default origin", async () => {
    const { impl } = stubFetch(
      routes({ [`${V1}/data-quality`]: { body: { window_from: "2025-12-01", window_to: "2026-02-20" } } }),
    );
    renderPage();
    const originInput = await screen.findByLabelText(/Forecast origin/);
    expect(originInput).toHaveValue("2026-03-01");
    expect(await screen.findByText(/Latest data for this store: 2026-02-20/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Use the latest data date" }));
    expect(originInput).toHaveValue("2026-02-20");
    await computeFor(["SKU-A"]);
    expect(previewBody(impl)).toMatchObject({ origin_date: "2026-02-20" });
  });

  it("says when a store has no committed data", async () => {
    stubFetch(routes({ [`${V1}/data-quality`]: { body: { window_from: null, window_to: null } } }));
    renderPage();
    expect(await screen.findByText("No committed data for this store yet.")).toBeInTheDocument();
  });

  it("shows no hint when the data is current", async () => {
    stubFetch(routes());
    renderPage();
    await screen.findByLabelText(/Forecast origin/);
    expect(screen.queryByRole("button", { name: "Use the latest data date" })).toBeNull();
  });

  it("computes nothing until products are chosen", async () => {
    const { calls } = stubFetch(routes());
    renderPage();
    expect(await screen.findByRole("button", { name: "Compute forecast" })).toBeDisabled();
    expect(calls.some((url) => url.includes("forecast-previews"))).toBe(false);
  });

  it("shows a server refusal with its code instead of a result", async () => {
    stubFetch(
      routes({
        [`${V1}/forecast-previews`]: problem(422, "origin_not_completed", "Invalid request", {
          detail: "origin_date must be before the store's current date (2026-03-02)",
        }),
      }),
    );
    renderPage();
    await userEvent.click(await screen.findByRole("checkbox", { name: /SKU-A/ }));
    await userEvent.click(screen.getByRole("button", { name: "Compute forecast" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("origin_not_completed");
    expect(screen.queryByRole("region", { name: "Forecast result" })).toBeNull();
  });
});

describe("a produced forecast", () => {
  it("is labelled estimated and not stored, and every median has its intervals", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A"]);
    expect(within(result).getAllByText("Not stored")).not.toHaveLength(0);
    const card = within(result).getByRole("article", { name: "Forecast for SKU-A" });
    expect(within(card).getAllByText("estimated").length).toBeGreaterThan(0);
    const table = within(card).getByRole("table", { name: /Estimated demand per day, in each/ });
    const header = within(table).getAllByRole("columnheader").map((h) => h.textContent);
    expect(header).toEqual([
      "Date",
      "Median",
      "50% interval",
      "80% interval",
      "90% interval",
      "98% interval",
      "Mean",
    ]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("2026-03-02");
    expect(within(rows[0] as HTMLElement).getAllByRole("cell").map((c) => c.textContent)).toEqual([
      "2026-03-02",
      "9",
      "7–11",
      "5–13",
      "4–14",
      "2–18",
      "9.25",
    ]);
    expect(within(rows[0] as HTMLElement).getByText("9.25")).toHaveAttribute("title", "exact: 9.25");
    expect(within(card).getByText(/Totals over several days are not shown/)).toBeInTheDocument();
  });

  it("shows flags in plain language, most serious first", async () => {
    const degraded = series("SKU-A", {
      primary: {
        ...series("SKU-A").primary,
        degraded: true,
        flags: [
          { code: "intermittent_demand", severity: "info", text: "Sells on only some days." },
          { code: "fallback_used", severity: "degraded", text: "Another model produced this forecast." },
        ],
      },
    });
    stubFetch(routes({ [`${V1}/forecast-previews`]: { body: preview({ series: [degraded] }) } }));
    renderPage();
    const result = await computeFor(["SKU-A"]);
    const card = within(result).getByRole("article", { name: "Forecast for SKU-A" });
    // once in the card header (the forecast is degraded) and once as the flag's severity
    expect(within(card).getAllByText("degraded", { selector: ".badge" })).toHaveLength(2);
    const items = card.querySelectorAll(".flags li");
    expect(items[0]).toHaveTextContent("Another model produced this forecast.");
    expect(items[1]).toHaveTextContent("Sells on only some days.");
  });

  it("draws missing days as marks, never as points, with a legend that says unknown is not zero", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A"]);
    const card = within(result).getByRole("article", { name: "Forecast for SKU-A" });
    const chart = within(card).getByRole("img", { name: /Sales history and forecast for SKU-A/ });
    const marks = [...chart.querySelectorAll("[data-kind]")].map((e) => e.getAttribute("data-kind"));
    expect(marks.filter((k) => k === "missing")).toHaveLength(1);
    expect(marks.filter((k) => k === "censored")).toHaveLength(1);
    expect(marks.filter((k) => k === "zero_claimed")).toHaveLength(1);
    expect(chart.querySelectorAll("circle, rect.pt")).toHaveLength(8); // 10 days, 2 masked
    expect(within(card).getByText(/missing: unknown, not zero/)).toBeInTheDocument();
    expect(chart.querySelector("[data-band='98']")).not.toBeNull();
    expect(chart.querySelector("[data-testid='forecast-median']")?.getAttribute("d")).toMatch(/^M/);
  });

  it("overlays the baseline only when asked", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A"]);
    const card = within(result).getByRole("article", { name: "Forecast for SKU-A" });
    const chart = within(card).getByRole("img");
    expect(chart.querySelector(".baseline-median")).toBeNull();
    await userEvent.click(within(card).getByRole("checkbox", { name: /Show the baseline \(historical_mean\)/ }));
    expect(chart.querySelector(".baseline-median")).not.toBeNull();
  });
});

describe("a product that is not forecast", () => {
  it("says why, shows no forecast table, and never draws a zero line", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A", "SKU-B"]);
    // one product at a time: the first is shown, the others are a tab away
    expect(within(result).queryByRole("article", { name: "Forecast for SKU-B" })).toBeNull();
    await userEvent.click(within(result).getByRole("tab", { name: /SKU-B/ }));
    const card = within(result).getByRole("article", { name: "Forecast for SKU-B" });
    expect(within(card).getByText("Unknown demand: no forecast is made.")).toBeInTheDocument();
    expect(within(card).getByText(/This is not the same as zero demand/)).toBeInTheDocument();
    expect(within(card).getByText("no_demand_observed")).toBeInTheDocument();
    expect(within(card).queryByRole("table", { name: /Estimated demand/ })).toBeNull();
    const chart = within(card).getByRole("img");
    expect(chart.querySelector("[data-testid='forecast-median']")?.getAttribute("d")).toBe("");
    expect(within(card).queryByText("estimated")).toBeNull(); // nothing estimated to label
    expect(within(card).queryByText(/estimated median/)).toBeNull(); // nor in the legend
    // no model ran, so a note about model settings would mislead
    expect(within(card).queryByText(/Model settings are initial defaults/)).toBeNull();
  });

  it("is still listed with its data summary", async () => {
    stubFetch(routes({ [`${V1}/forecast-previews`]: { body: preview({ series: [NOT_PRODUCED("SKU-B")] }) } }));
    renderPage();
    const result = await computeFor(["SKU-B"]);
    const card = within(result).getByRole("article", { name: "Forecast for SKU-B" });
    expect(within(card).getByText(/missing \(unknown, not zero\)/)).toBeInTheDocument();
  });
});

describe("the baseline comparison", () => {
  it("names its evidence class, says it is optimistic, and withholds small groups", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A"]);
    const panel = within(result).getByTestId("comparison");
    expect(panel).toHaveTextContent("Evidence class A · optimistic");
    expect(panel).toHaveTextContent("These results are optimistic.");
    expect(panel).toHaveTextContent("31.3% lower loss than historical_mean, interval 21.0% to 40.0%");
    expect(panel).toHaveTextContent("Withheld: 96 of 200 scored days needed");
    expect(panel).toHaveTextContent("80% interval held 83.0%");
    expect(panel).not.toHaveTextContent("Every comparison is withheld");
  });

  it("says how to get a number when every comparison is withheld", async () => {
    const allWithheld = {
      ...preview().comparison,
      comparisons: { seasonal_naive: { pooled: { withheld: true, n_common_targets: 168, n_series: 3 } } },
    };
    stubFetch(routes({ [`${V1}/forecast-previews`]: { body: preview({ comparison: allWithheld }) } }));
    renderPage();
    const result = await computeFor(["SKU-A"]);
    expect(within(result).getByTestId("comparison")).toHaveTextContent(
      "Every comparison is withheld: too few past days could be scored. Choose more products",
    );
  });

  it("is absent when it was not asked for", async () => {
    stubFetch(routes({ [`${V1}/forecast-previews`]: { body: preview({ comparison: null }) } }));
    renderPage();
    await computeFor(["SKU-A"]);
    expect(screen.queryByTestId("comparison")).toBeNull();
  });
});

describe("labelling", () => {
  it("labels demonstration data and shows no composite confidence score", async () => {
    stubFetch(
      routes({
        [`${V1}/me`]: ME("demonstration"),
        [`${V1}/forecast-previews`]: { body: preview({ data_origin: "demonstration" }) },
      }),
    );
    renderPage();
    const result = await computeFor(["SKU-A"]);
    expect(within(result).getByText(/Synthetic demonstration data/)).toBeInTheDocument();
    expect(result.textContent.toLowerCase()).not.toContain("confidence");
  });

  it("shows provenance hashes", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A"]);
    expect(within(result).getByText("0123456789abcdef".repeat(4))).toBeInTheDocument();
    await waitFor(() => {
      expect(within(result).getAllByText("cd".repeat(32)).length).toBeGreaterThan(0);
    });
  });
});

describe("the evidence under each forecast", () => {
  it("links every source batch to Evidence and says nothing is stored", async () => {
    stubFetch(routes());
    renderPage();
    await computeFor(["SKU-A"]);
    const panel = await screen.findByRole("region", { name: "Evidence for SKU-A" });
    expect(screen.getByText(/computed on request, not stored/)).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: /^batch / })).toHaveAttribute(
      "href",
      "/history/11111111-1111-1111-1111-111111111111",
    );
    expect(within(panel).getByText("cd".repeat(32))).toBeInTheDocument();
    expect(within(panel).getByText("42")).toBeInTheDocument();
  });
});

describe("the headline", () => {
  it("states the first day's median with its 80% interval, never a bare number", async () => {
    stubFetch(routes());
    renderPage();
    const result = await computeFor(["SKU-A"]);
    const card = within(result).getByRole("article", { name: "Forecast for SKU-A" });
    expect(card.querySelector(".headline")).toHaveTextContent("2026-03-02: median 9 each, 80% interval 5–13.");
  });
});

describe("saving a preview as a stored run", () => {
  it("sends the preview's exact request, including its knowledge time, and links the run", async () => {
    const stored = { run_id: "run-1", created: true, content_sha256: preview().content_sha256 };
    const { impl } = stubFetch(routes({ [`${V1}/forecast-runs`]: { status: 201, body: stored } }));
    renderPage();
    const result = await computeFor(["SKU-A"]);
    await userEvent.click(within(result).getByRole("button", { name: "Save as forecast run" }));
    expect(await within(result).findByRole("link", { name: /^run-1/ })).toHaveAttribute("href", "/runs/run-1");
    expect(within(result).getByText(/content hash equals this preview's/)).toBeInTheDocument();
    const call = impl.mock.calls.find((c) => typeof c[0] === "string" && c[0].endsWith("/forecast-runs"));
    expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({
      store_id: preview().store.id,
      origin_date: preview().origin_date,
      as_of: preview().as_of,
      policy_id: "slice_v0",
    });
  });
});
