import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { readState } from "./state";

// Forecast Explorer v0 against the REAL backend and memreda_test. Nothing is mocked.
const API = "http://127.0.0.1:8000/api/v1";
const state = readState();

async function signIn(page: Page, token: string): Promise<void> {
  await page.goto("/");
  await page.locator("#token").fill(token);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("origin-banner")).toBeVisible();
}

/** Go to a page through the sidebar. Data Import, Data Quality and Catalog sit inside the
 * Data workspace; History is the Evidence workspace and Forecast is ORACLE. */
const DATA_SECTIONS = new Set(["Data Import", "Data Quality", "Catalog"]);
const WORKSPACE_FOR: Record<string, string> = { History: "Evidence", Forecast: "ORACLE" };
function nav(page: Page, name: string) {
  const main = page.getByRole("navigation", { name: "Main" });
  return {
    click: async (): Promise<void> => {
      if (DATA_SECTIONS.has(name)) {
        await main.getByRole("link", { name: /^Data/ }).click();
        await page
          .getByRole("navigation", { name: "Data sections" })
          .getByRole("link", { name, exact: true })
          .click();
        return;
      }
      await main.getByRole("link", { name: new RegExp(`^${WORKSPACE_FOR[name] ?? name}`) }).click();
      // Evidence opens on forecast runs; import history is its second tab.
      if (name === "History") await page.getByRole("tab", { name: "Import batches" }).click();
    },
  };
}

async function post(request: APIRequestContext, token: string, path: string, data: unknown) {
  const response = await request.post(`${API}${path}`, { data, headers: { Authorization: token } });
  expect(response.status(), await response.text()).toBeLessThan(300);
  return (await response.json()) as { id: string };
}

/** Yesterday in Lagos as YYYY-MM-DD: the latest origin the server accepts. */
function lagosYesterday(): string {
  const today = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Africa/Lagos",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
  return new Date(Date.parse(`${today}T00:00:00Z`) - 86_400_000).toISOString().slice(0, 10);
}

async function chooseStore(page: Page, code: string): Promise<void> {
  const select = page.getByLabel("Store", { exact: true });
  const value = await select.locator("option", { hasText: code }).getAttribute("value");
  await select.selectOption(value ?? "");
}

test.describe("forecast explorer", () => {
  test("synthetic demonstration store: every SKU shows its intended outcome", async ({ page }) => {
    test.setTimeout(180_000);
    await signIn(page, state.demo.token);
    await chooseStore(page, "DEMO-LAGOS-02");
    await nav(page, "Forecast").click();
    await expect(page.getByRole("heading", { name: "ORACLE", exact: true })).toBeVisible();
    await page.getByLabel("Find products").fill("DEMO-FC");
    const picks = page.getByRole("list", { name: "Products to forecast" }).getByRole("checkbox");
    await expect(picks).toHaveCount(12);
    for (const box of await picks.all()) await box.check();
    await expect(page.getByLabel("Forecast origin (last day of data used)")).toHaveValue(lagosYesterday());
    // The demo data ends on the day it was seeded, which may be days ago in a reused test
    // database. Forecast from its last day, as a user would, so the test does not age.
    const useLatest = page.getByRole("button", { name: "Use the latest data date" });
    if (await useLatest.count()) await useLatest.click();
    await page.getByRole("button", { name: "Compute forecast" }).click();

    const result = page.getByRole("region", { name: "Forecast result" });
    await expect(result).toBeVisible({ timeout: 120_000 });
    await expect(result.getByText("Not stored", { exact: true })).toBeVisible();
    await expect(result.getByText(/Synthetic demonstration data/)).toBeVisible();
    await expect(result).toContainText("8 forecast, 4 not forecast, of 12");

    // one product at a time: open its tab, then read its card
    const card = async (sku: string) => {
      await result.getByRole("tab", { name: new RegExp(`^${sku}\\s*(forecast|degraded|no forecast)$`) }).click();
      return result.getByRole("article", { name: `Forecast for ${sku}` });
    };
    const open = async (c: Locator, section: string) => {
      // the section's own summary (sections can contain nested details)
      const summary = c.locator("summary").filter({ hasText: section }).first();
      const isOpen = await summary.evaluate((el) => (el.parentElement as HTMLDetailsElement).open);
      if (!isOpen) await summary.click();
    };
    for (const [sku, code] of [
      ["DEMO-FC-NODEMAND", "no_demand_observed"],
      ["DEMO-FC-STALE", "stale_history"],
      ["DEMO-FC-COLD", "cold_start"],
      ["DEMO-FC-CENSORED", "censored_history"],
    ] as const) {
      const c = await card(sku);
      await expect(c.getByText("Unknown demand: no forecast is made.")).toBeVisible();
      await expect(c.getByText(code, { exact: true })).toBeVisible();
      await expect(c.getByRole("table", { name: /Estimated demand/ })).toHaveCount(0);
    }
    const smooth = await card("DEMO-FC-SMOOTH");
    await open(smooth, "Daily numbers");
    await expect(smooth.getByRole("table", { name: /Estimated demand per day, in each/ })).toBeVisible();
    await expect(smooth.getByRole("img", { name: /Sales history and forecast for DEMO-FC-SMOOTH/ })).toBeVisible();
    // a stockout run is left out of the history, never drawn as low sales
    await expect((await card("DEMO-FC-STOCKOUT")).locator("[data-kind='censored']")).toHaveCount(10);
    // missing upload days are marks, not values
    expect(await (await card("DEMO-FC-GAPPY")).locator("[data-kind='missing']").count()).toBeGreaterThan(5);
    // a new product's early covered zeros are left out as "before the first sale", and it says so
    const newSku = await card("DEMO-FC-NEWSKU");
    await expect(newSku.locator("[data-kind='pre_exposure']")).toHaveCount(0); // outside the 8-week view
    await open(newSku, "Data behind this forecast");
    await expect(newSku.getByText(/120 before the first sale or stock/)).toBeVisible();
    await expect(newSku.getByText(/Zero-sales days before the product's first recorded sale/)).toBeVisible();

    const comparison = result.getByTestId("comparison");
    await expect(comparison).toContainText("Evidence class A · optimistic");
    await expect(comparison).toContainText("not an estimate of production error");
    await expect(page.getByText(/confidence/i)).toHaveCount(0);
  });

  test("live tenant: a CSV uploaded through the import screen can be forecast", async ({
    page,
    request,
  }) => {
    test.setTimeout(180_000);
    const { token } = state.forecastLive;
    await post(request, token, "/stores", { code: "E2E-FC", name: "E2E Forecast Store" });
    await post(request, token, "/products", { sku: "FC-RICE", name: "Synthetic Rice 5kg", base_unit: "each" });
    await post(request, token, "/mapping-profiles", {
      name: "e2e forecast daily",
      spec: {
        dataset_kind: "sales_daily",
        file: { encoding: "utf-8", delimiter: ",", header_row: 1 },
        columns: {
          business_date: { source_column: "Date" },
          product_ref: { source_column: "Item Code" },
          quantity: { source_column: "Qty" },
        },
        date_format: "%Y-%m-%d",
        number: { decimal_separator: ".", thousands_separator: "" },
        product_match: { by: "code", source_system: "e2e" },
      },
    });

    // 70 synthetic days ending yesterday, with a weekly rhythm and three days not uploaded
    const end = lagosYesterday();
    const rows = ["Date,Item Code,Qty"];
    const weekly = [10, 12, 8, 9, 15, 20, 5];
    const skipped = new Set([20, 21, 22]);
    for (let i = 69; i >= 0; i--) {
      if (skipped.has(i)) continue;
      const date = new Date(Date.parse(`${end}T00:00:00Z`) - i * 86_400_000);
      rows.push(`${date.toISOString().slice(0, 10)},FC-RICE,${String(weekly[date.getUTCDay()] ?? 0)}`);
    }
    const csv = rows.join("\r\n") + "\r\n";

    await signIn(page, token);
    await chooseStore(page, "E2E-FC");
    // the SKU is matched by code alias; the import screen offers to add it
    const product = await (
      await request.get(`${API}/products`, { params: { q: "FC-RICE" }, headers: { Authorization: token } })
    ).json() as { id: string }[];
    await post(request, token, `/products/${product[0]?.id ?? ""}/aliases`, {
      source_system: "e2e",
      kind: "code",
      value: "FC-RICE",
    });

    await nav(page, "Data Import").click();
    await page.getByLabel("Mapping profile").selectOption({ label: "e2e forecast daily (version 1)" });
    await page.locator("#file").setInputFiles({
      name: "e2e_forecast_rice.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(csv),
    });
    await page.getByRole("button", { name: "Upload file" }).click();
    await page.getByRole("button", { name: "Validate file" }).click();
    await expect(page.locator(".stat").filter({ hasText: "Will be imported" })).toContainText("67");
    await page.getByRole("button", { name: /^Commit 67 observations/ }).click();
    await expect(page.getByRole("heading", { name: "Committed" })).toBeVisible();

    await nav(page, "Forecast").click();
    await page.getByLabel("Find products").fill("FC-RICE");
    await page.getByRole("checkbox", { name: /FC-RICE/ }).check();
    await page.getByRole("button", { name: "Compute forecast" }).click();
    const result = page.getByRole("region", { name: "Forecast result" });
    await expect(result).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId("origin-banner")).toContainText("Live data");
    const card = result.getByRole("article", { name: "Forecast for FC-RICE" });
    const open = async (section: string) => {
      await card.locator("summary", { hasText: section }).click();
    };
    await open("Daily numbers");
    await expect(card.getByRole("table", { name: /Estimated demand per day/ })).toBeVisible();
    // the three days that were not uploaded are unknown, not zero. So are the 112 days of the
    // 182-day window before the store's first upload: the calendar is kept, nothing is filled.
    for (const i of skipped) {
      const date = new Date(Date.parse(`${end}T00:00:00Z`) - i * 86_400_000).toISOString().slice(0, 10);
      await expect(card.locator("[data-kind='missing']").filter({ hasText: date })).toHaveCount(1);
      await expect(card.locator("[data-kind]").filter({ hasText: date })).toHaveCount(1);
    }
    await open("Data behind this forecast");
    await expect(card.getByText(/115 missing \(unknown, not zero\)/)).toBeVisible();
    // the forecast names the batch it came from
    await open("Evidence");
    await expect(card.getByText("Read from")).toBeVisible();

    // store the preview as a run, open it, and verify it against the real backend
    await result.getByRole("button", { name: "Save as forecast run" }).click();
    await expect(result.getByText(/content hash equals this preview's/)).toBeVisible({ timeout: 60_000 });
    await result.getByRole("link", { name: /…/ }).first().click();
    await expect(page.getByRole("heading", { name: "Forecast run" })).toBeVisible();
    await page.getByRole("button", { name: "Verify this run" }).click();
    await expect(page.getByTestId("verify-result")).toContainText("Match", { timeout: 60_000 });
    await expect(page.getByRole("table", { name: "Stored series" })).toContainText("FC-RICE");
  });
});
