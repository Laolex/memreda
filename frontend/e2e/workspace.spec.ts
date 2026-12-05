import { createHash } from "node:crypto";

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { readState } from "./state";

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

async function post(
  request: APIRequestContext,
  token: string,
  path: string,
  data: unknown,
): Promise<{ id: string }> {
  const response = await request.post(`${API}${path}`, {
    data,
    headers: { Authorization: token },
  });
  expect(response.status(), await response.text()).toBeLessThan(300);
  return (await response.json()) as { id: string };
}

// A realistic synthetic export: a decimal-comma-free daily sales file with five problems.
const CSV = [
  "Date,Item Code,Qty",
  "01/02/2026,RICE-1,5",
  "01/02/2026,POS-MILK,3",
  "02/02/2026,RICE-1,abc",
  "02/02/2026,SKU-OIL,2",
  "03/02/2026,RICE-1,-1",
  "",
].join("\r\n");

test.describe("live tenant: a realistic CSV import, end to end", () => {
  test("upload, review rejected rows, fix the catalog, commit, inspect, withdraw", async ({
    page,
    request,
  }) => {
    const { token } = state.live;
    // The catalog is set up through the real API (the UI browses it but does not edit products).
    await post(request, token, "/stores", { code: "E2E-1", name: "E2E Store" });
    await post(request, token, "/products", { sku: "RICE-1", name: "Synthetic Rice", base_unit: "each" });
    await post(request, token, "/products", { sku: "SKU-OIL", name: "Synthetic Oil", base_unit: "each" });
    const milk = await post(request, token, "/products", {
      sku: "MILK-1",
      name: "Synthetic Milk",
      base_unit: "each",
    });
    expect(milk.id).toBeTruthy();

    await signIn(page, token);

    // --- context: live data, never labelled as a demonstration
    await expect(page.getByTestId("origin-banner")).toContainText("Live data");
    await expect(page.getByText("DEMO · SYNTHETIC DATA")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
    await expect(page.getByText("No files imported for this store yet")).toBeVisible();

    // --- step 1: no profile exists yet, so the UI says so and offers to create one
    await nav(page, "Data Import").click();
    await expect(page.getByText("No mapping profile for this kind of file yet")).toBeVisible();
    await page.getByLabel("Profile name").fill("e2e daily");
    await page.getByRole("button", { name: "Save profile" }).click();
    await expect(page.getByText("Profile saved as version 1")).toBeVisible();
    // the profile just created is already chosen
    await expect(page.getByLabel("Mapping profile")).toHaveValue(/[0-9a-f-]{36}/);

    await page.locator("#file").setInputFiles({
      name: "e2e_daily_sales.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(CSV),
    });
    await page.getByRole("button", { name: "Upload file" }).click();

    // --- step 2: validate
    await expect(page.getByRole("button", { name: "Validate file" })).toBeVisible();
    const batchUrl = page.url();
    await page.getByRole("button", { name: "Validate file" }).click();

    // --- step 3: review. Rejected rows stay visible with their exact value and reason.
    await expect(page.getByRole("heading", { name: /Review validation run 1/ })).toBeVisible();
    await expect(page.locator(".stat").filter({ hasText: "Rows read" })).toContainText("5");
    await expect(page.locator(".stat").filter({ hasText: "Will be imported" })).toContainText("2");
    await expect(page.locator(".stat").filter({ hasText: "Rejected (not imported)" })).toContainText("3");
    const issues = page.locator("table.issues");
    await expect(issues.getByText("POS-MILK")).toBeVisible();
    await expect(issues.getByText("abc")).toBeVisible();
    await expect(issues.getByText("-1", { exact: true })).toBeVisible();
    await expect(issues).toContainText("Product not found in the catalog");
    await expect(issues).toContainText("Value is not a valid number");
    await expect(issues).toContainText("Negative quantity");
    // Explain: plain-language meaning, what to do, and the exact source row
    await issues.getByRole("button", { name: "Explain" }).first().click();
    await expect(page.getByText("What this means.").first()).toBeVisible();
    await expect(page.getByText("What to do.").first()).toBeVisible();
    await expect(page.getByLabel(/Source row at line/).first()).toBeVisible();

    // --- fix the catalog from the review screen: POS-MILK means MILK-1
    await expect(page.getByText("1 product value in this file are not in the catalog")).toBeVisible();
    await page.getByLabel("Search products for POS-MILK").fill("milk");
    await page.getByLabel("Product for POS-MILK").selectOption({ label: "MILK-1 · Synthetic Milk" });
    await page.getByRole("button", { name: "Add alias" }).click();
    await expect(page.getByText("Alias added")).toBeVisible();
    await page.getByRole("button", { name: "Validate again" }).click();
    await expect(page.getByRole("heading", { name: /Review validation run 2/ })).toBeVisible();
    await expect(page.locator(".stat").filter({ hasText: "Will be imported" })).toContainText("3");
    await expect(page.locator(".stat").filter({ hasText: "Rejected (not imported)" })).toContainText("2");

    // --- step 4: decide. Partial commit needs an explicit acknowledgement.
    const commit = page.getByRole("button", { name: /^Commit 3 observations/ });
    await expect(commit).toBeDisabled();
    await page.getByLabel(/I understand that 2 rejected rows will not be imported/).check();
    await expect(commit).toBeEnabled();

    // A completeness claim over a date with a rejected row is explained and blocked up front.
    await page.getByLabel(/This file reports every sale of every product/).check();
    await page.getByLabel("From", { exact: true }).fill("2026-02-01");
    await page.getByLabel("To", { exact: true }).fill("2026-02-02");
    await expect(page.getByRole("alert").filter({ hasText: "2026-02-02" })).toBeVisible();
    await expect(commit).toBeDisabled();
    await page.getByLabel("To", { exact: true }).fill("2026-02-01");
    await expect(commit).toBeEnabled();

    await commit.click();
    await expect(page.getByRole("heading", { name: "Committed" })).toBeVisible();
    await expect(page.getByText("3 observations were committed")).toBeVisible();
    await expect(page.getByText("A completeness claim was recorded")).toBeVisible();

    // --- the same bytes cannot be imported twice while the batch is live
    await nav(page, "Data Import").click();
    await page.getByLabel("Mapping profile").selectOption({ label: "e2e daily (version 1)" });
    await page.locator("#file").setInputFiles({
      name: "same_bytes_renamed.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(CSV),
    });
    await page.getByRole("button", { name: "Upload file" }).click();
    await expect(
      page.getByText("This exact file was already uploaded with this profile for this store."),
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Open that upload" })).toBeVisible();

    // --- data quality: missing is shown as unknown, never as zero
    await nav(page, "Data Quality").click();
    await expect(page.getByRole("heading", { name: "Data Quality" })).toBeVisible();
    await expect(page.getByText("Unknown (missing)").first()).toBeVisible();
    await page.getByRole("button", { name: "Show days for RICE-1" }).click();
    await page.getByRole("button", { name: "Show as table" }).click();
    const dayTable = page.locator("table", {
      has: page.getByRole("columnheader", { name: "Sold (base units)" }),
    });
    const riceDays = dayTable;
    // RICE-1: 1 Feb observed 5; 2 Feb has only a rejected row and no claim -> unknown, not 0
    await expect(riceDays.getByRole("row", { name: /2026-02-01/ })).toContainText("5");
    const unknownRow = riceDays.getByRole("row", { name: /2026-02-02/ });
    await expect(unknownRow).toContainText("unknown (missing)");
    await expect(unknownRow.locator(".qty-missing")).toHaveText("unknown");
    await expect(unknownRow).not.toContainText(/\b0\b/);
    // SKU-OIL on the claimed day has no row: a true zero, labelled as such
    await page.getByRole("button", { name: "Hide days for RICE-1" }).click();
    await page.getByRole("button", { name: "Show days for SKU-OIL" }).click();
    await page.getByRole("button", { name: "Show as table" }).click();
    await expect(dayTable.getByRole("row", { name: /2026-02-01/ })).toContainText("true zero");

    // --- history: exact source identity, runs, events
    await nav(page, "History").click();
    await page.getByRole("link", { name: "e2e_daily_sales.csv" }).click();
    const sha = createHash("sha256").update(Buffer.from(CSV)).digest("hex");
    await expect(page.locator("code.hash").first()).toHaveText(sha);
    await expect(page.getByRole("row", { name: /^2 /i }).first()).toBeVisible();
    await expect(page.getByText("Committed", { exact: true }).first()).toBeVisible();

    // --- historical inspection: just before the commit nothing was known; now it is
    await page.getByRole("button", { name: "Inspect data just before this" }).first().click();
    const compare = page.getByRole("table", { name: "Then versus now" });
    await expect(compare).toBeVisible();
    await expect(compare.getByRole("row", { name: /Committed batches/ })).toContainText("0");
    await expect(page.getByText("This batch was not part of what was known then")).toBeVisible();
    await page.getByRole("button", { name: "Inspect data as of this moment" }).first().click();
    await expect(page.getByText("This batch is part of what was known then")).toBeVisible();

    // --- withdraw: history keeps the batch and the reason, and earlier moments still show it
    await page.goto(batchUrl);
    await page.getByRole("button", { name: "Withdraw this batch…" }).click();
    await page.getByLabel(/Reason \(required/).fill("E2E: wrong period");
    await page.getByRole("button", { name: "Withdraw batch" }).click();
    await expect(page.getByRole("heading", { name: "This batch was withdrawn" })).toBeVisible();
    await page.getByRole("link", { name: "See the full history of this batch" }).click();
    await expect(page.getByText("Withdrawn (retracted)").first()).toBeVisible();
    await expect(page.getByText("reason: “E2E: wrong period”")).toBeVisible();
    await page.getByRole("button", { name: "Inspect data as of this moment" }).first().click();
    // the commit event's own link is first; the withdrawal moment shows the batch gone
    await page.getByRole("button", { name: "Inspect data just before this" }).last().click();
    await expect(page.getByText("This batch is part of what was known then")).toBeVisible();

    // --- after withdrawal the same file may be imported again, as a new batch
    await nav(page, "Data Import").click();
    await page.getByLabel("Mapping profile").selectOption({ label: "e2e daily (version 1)" });
    await page.locator("#file").setInputFiles({
      name: "e2e_daily_sales_again.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(CSV),
    });
    await page.getByRole("button", { name: "Upload file" }).click();
    await expect(page.getByRole("button", { name: "Validate file" })).toBeVisible();
    expect(page.url()).not.toBe(batchUrl);
  });
});

test.describe("demonstration tenant", () => {
  test("is labelled everywhere and contains every state the screens explain", async ({ page }) => {
    await signIn(page, state.demo.token);
    await expect(page.getByTestId("origin-banner")).toContainText("DEMO · SYNTHETIC DATA");
    await expect(page.getByTestId("origin-banner")).toContainText("synthetic");

    // Command Center: labelled tenant, seeded batches, quality overview with unknown days
    await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
    await expect(page.getByText("Demo (seeded)").first()).toBeVisible();
    await expect(page.getByText("Unknown (missing)").first()).toBeVisible();

    // Catalog: search by alias, inspect conversions and supplier terms with lead times
    await nav(page, "Catalog").click();
    await page.getByPlaceholder("SKU, name or POS alias").fill("pos-1001");
    await page.getByRole("button", { name: "Inspect DEMO-MILK-400G" }).click();
    await expect(page.getByText("1 carton =")).toBeVisible();
    await expect(page.getByText("24").first()).toBeVisible();
    await expect(page.getByText("2–4 days")).toBeVisible();
    await expect(page.getByText("current").first()).toBeVisible();
    await page.getByRole("tab", { name: /Catalog checks/ }).click();
    await expect(page.getByText("No POS alias").first()).toBeVisible();
    await page.getByRole("tab", { name: /Import values to resolve/ }).click();
    await expect(page.getByRole("cell", { name: /^POS-2001 in Item Code/ })).toBeVisible();

    // Data quality: true zeros, unknown days and a stockout flag are all present and distinct
    await nav(page, "Data Quality").click();
    await expect(page.getByText("Declared complete").first()).toBeVisible();
    await expect(page.getByText("Potentially censored sales (stock-outs)")).toBeVisible();
    await expect(page.getByText("zero stock").first()).toBeVisible();
    await expect(page.getByText("Missing is not zero.").first()).toBeVisible();

    // History: seeded batches are labelled, the withdrawn one says why
    await nav(page, "History").click();
    await expect(page.getByText("Demo (seeded)").first()).toBeVisible();
    await expect(page.getByText("Withdrawn (retracted)").first()).toBeVisible();
    await page.getByRole("link", { name: "demo_receipt_lines_wrong_store.csv" }).click();
    await expect(page.getByText("Demo: exported from the wrong store")).toBeVisible();
  });

  test("the demonstration tenant's data never appears in the live tenant", async ({ page }) => {
    await signIn(page, state.live.token);
    await nav(page, "Catalog").click();
    await expect(page.getByText("DEMO-MILK-400G")).toHaveCount(0);
    await nav(page, "History").click();
    await expect(page.getByText("Demo (seeded)")).toHaveCount(0);
  });
});

test.describe("sign-in and errors", () => {
  test("a bad token is rejected with a clear message and nothing is shown", async ({ page }) => {
    await page.goto("/");
    await page.locator("#token").fill("Dev not-a-real-token.signature");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Sign-in failed" })).toBeVisible();
    await expect(page.getByText("invalid_credentials")).toBeVisible();
    await expect(page.getByTestId("origin-banner")).toHaveCount(0);
  });
});
