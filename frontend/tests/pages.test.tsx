import { QueryClient } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { getToken, setToken } from "../src/auth/token";
import { IssueTable } from "../src/components/IssueTable";
import { ImportPage } from "../src/pages/Import";
import { problem, renderApp, stubFetch, type Routes as StubRoutes } from "./helpers";

const V1 = "/api/v1";

const ISSUE_CODES = {
  body: [
    {
      code: "unknown_product",
      severity: "error",
      level: "row",
      title: "Product not found in the catalog",
      meaning: "No SKU or alias matches this value. Memreda never guesses a match.",
      remedy: "Add the value as an alias of the right product, then validate again.",
    },
    {
      code: "invalid_number",
      severity: "error",
      level: "row",
      title: "Value is not a valid number",
      meaning: "Only plain numbers are accepted.",
      remedy: "Correct the value.",
    },
  ],
};

const issue = (ordinal: number, line: number, code: string, raw: string | null, column = "Qty") => ({
  ordinal,
  line_number: line,
  column,
  code,
  severity: "error",
  raw_value: raw,
  message: `message for ${code}`,
  details: {},
});

describe("IssueTable keeps rejected rows visible and explainable", () => {
  it("shows the exact raw value, the plain-language reason, and the explanation on demand", async () => {
    stubFetch({
      [`${V1}/issue-codes`]: ISSUE_CODES,
      [`${V1}/import-batches/b1/issues`]: {
        body: {
          run_number: 1,
          next_after: null,
          issues: [
            issue(1, 3, "unknown_product", "  POS-9 ", "Item Code"),
            issue(2, 4, "invalid_number", "1O"),
          ],
        },
      },
      [`${V1}/import-batches/b1/raw-rows/3`]: {
        body: { line_number: 3, header: ["Date", "Item Code", "Qty"], cells: ["01/02/2026", "  POS-9 ", "2"] },
      },
    });
    renderApp(<IssueTable batchId="b1" run={1} codesPresent={["unknown_product", "invalid_number"]} />);

    // the exact text, with whitespace made visible (trimming is part of what is explained)
    expect(await screen.findByText("··POS-9·")).toBeInTheDocument();
    expect(screen.getByText("1O")).toBeInTheDocument();
    expect(within(document.querySelector("table.issues") as HTMLElement).getByText("Product not found in the catalog")).toBeInTheDocument();
    expect(within(document.querySelector("table.issues") as HTMLElement).getByText("Value is not a valid number")).toBeInTheDocument();
    expect(screen.getAllByTitle("Row rejected: it will not be imported.", { exact: false }).length).toBeGreaterThan(0);

    await userEvent.click(screen.getAllByRole("button", { name: "Explain" })[0] as HTMLElement);
    expect(screen.getByText(/never guesses a match/)).toBeInTheDocument();
    expect(screen.getByText(/Add the value as an alias/)).toBeInTheDocument();
    const source = await screen.findByRole("table", { name: "Source row at line 3" });
    expect(within(source).getByText("Item Code")).toBeInTheDocument(); // header names
    expect(within(source).getByText("··POS-9·")).toBeInTheDocument(); // exact stored cell
  });

  it("explains an empty result instead of showing an empty table", async () => {
    stubFetch({
      [`${V1}/issue-codes`]: ISSUE_CODES,
      [`${V1}/import-batches/b1/issues`]: { body: { run_number: 1, issues: [], next_after: null } },
    });
    renderApp(<IssueTable batchId="b1" run={1} codesPresent={[]} />);
    expect(await screen.findByText("Nothing to show with these filters")).toBeInTheDocument();
    expect(screen.getByText(/No row or file errors were found in this run/)).toBeInTheDocument();
  });

  it("shows an error panel when issues cannot be loaded", async () => {
    stubFetch({
      [`${V1}/issue-codes`]: ISSUE_CODES,
      [`${V1}/import-batches/b1/issues`]: problem(404, "import_batch_not_found", "Import batch not found"),
    });
    renderApp(<IssueTable batchId="b1" run={1} codesPresent={[]} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("import_batch_not_found");
  });

  it("offers paging when the server says there are more", async () => {
    stubFetch({
      [`${V1}/issue-codes`]: ISSUE_CODES,
      [`${V1}/import-batches/b1/issues`]: {
        body: { run_number: 1, issues: [issue(1, 3, "invalid_number", "x")], next_after: 1 },
      },
    });
    renderApp(<IssueTable batchId="b1" run={1} codesPresent={["invalid_number"]} />);
    await screen.findByText("x");
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  });
});

// ---------------------------------------------------------------- the decision

function batch(state: string, run: object | null, extra: object = {}) {
  return {
    id: "b1",
    store_id: "s1",
    profile_id: "p1",
    source_file_id: "f1",
    dataset_kind: "sales_daily",
    original_filename: "sales.csv",
    origin: "upload",
    state,
    latest_run: run ? 1 : 0,
    failure_code: null,
    created_by: "ada@example.test",
    created_at: "2026-02-10T08:00:00.000000Z",
    committed_at: state === "committed" ? "2026-02-10T08:05:00.000000Z" : null,
    committed_by: state === "committed" ? "ada@example.test" : null,
    latest_validation: run,
    source_file: { content_sha256: "ab".repeat(32), byte_size: 321 },
    profile: { id: "p1", name: "pos daily", version: 1, spec_sha256: "cd".repeat(32) },
    retraction: null,
    runs: [],
    events: [],
    ...extra,
  };
}

const run = (accepted: number, rejected: number, profile: object = {}) => ({
  run_number: 1,
  outcome: "validated",
  rows_total: accepted + rejected,
  rows_accepted: accepted,
  rows_rejected: rejected,
  rows_with_warnings: 0,
  result_sha256: "ef".repeat(32),
  created_by: "ada@example.test",
  created_at: "2026-02-10T08:01:00.000000Z",
  quality_profile: {
    dataset_kind: "sales_daily",
    rows_total: accepted + rejected,
    business_date_min: "2026-02-01",
    business_date_max: "2026-02-04",
    dates_with_rejected_rows: ["2026-02-02"],
    rejected_rows_without_date: 0,
    distinct_products: 2,
    zero_quantity_rows: 0,
    quantity_base_total: "12",
    revenue_minor_total: 0,
    rows_with_revenue: 0,
    blank_lines_skipped: 0,
    duplicate_key_groups: 0,
    issues_by_code: { unknown_product: rejected },
    ...profile,
  },
});

function importRoutes(extra: StubRoutes = {}): StubRoutes {
  return {
    [`${V1}/issue-codes`]: ISSUE_CODES,
    [`${V1}/import-batches/b1/issues`]: {
      body: { run_number: 1, next_after: null, issues: [issue(1, 3, "unknown_product", "POS-9", "Item Code")] },
    },
    [`${V1}/ingestion/unresolved-references`]: { body: [] },
    ...extra,
  };
}

function renderImport() {
  return renderApp(
    <Routes>
      <Route path="/import/:batchId" element={<ImportPage />} />
    </Routes>,
    "/import/b1",
  );
}

describe("the commit decision", () => {
  it("cannot commit a partial file until the person acknowledges the rejected rows", async () => {
    stubFetch(importRoutes({ [`${V1}/import-batches/b1`]: { body: batch("validated", run(3, 2)) } }));
    renderImport();
    const commit = await screen.findByRole("button", { name: /^Commit 3 observations/ });
    expect(commit).toBeDisabled();
    expect(document.body.textContent).toMatch(/2 rejected rows will be left out/);
    await userEvent.click(screen.getByLabelText(/I understand that 2 rejected rows will not be imported/));
    expect(commit).toBeEnabled();
  });

  it("says plainly when nothing can be committed", async () => {
    stubFetch(importRoutes({ [`${V1}/import-batches/b1`]: { body: batch("validated", run(0, 4)) } }));
    renderImport();
    expect(await screen.findByText(/No row was accepted, so there is nothing to commit/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Commit 0 observations/ })).toBeDisabled();
  });

  it("blocks a completeness claim over a rejected date and explains why", async () => {
    stubFetch(importRoutes({ [`${V1}/import-batches/b1`]: { body: batch("validated", run(3, 2)) } }));
    renderImport();
    await userEvent.click(await screen.findByLabelText(/I understand that 2 rejected rows/));
    await userEvent.click(screen.getByLabelText(/This file reports every sale of every product/));
    expect(screen.getByText(/Only then can a day with no row be recorded as a/)).toBeInTheDocument();
    // the default range is 2026-02-01 to 2026-02-04, which contains the rejected date 2026-02-02
    expect(screen.getByRole("alert")).toHaveTextContent("2026-02-02");
    expect(screen.getByRole("button", { name: /^Commit 3 observations/ })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("To", { exact: true }));
    await userEvent.type(screen.getByLabelText("To", { exact: true }), "2026-02-01");
    expect(screen.getByRole("button", { name: /^Commit 3 observations/ })).toBeEnabled();
  });

  it("does not offer completeness claims for stock counts", async () => {
    stubFetch(
      importRoutes({
        [`${V1}/import-batches/b1`]: {
          body: batch("validated", run(5, 0), { dataset_kind: "inventory_snapshot" }),
        },
      }),
    );
    renderImport();
    await screen.findByRole("button", { name: /^Commit 5 observations/ });
    expect(screen.queryByText("Completeness (optional)")).toBeNull();
  });

  it("sends the reviewed run, the partial acknowledgement and the claim, then reports the outcome", async () => {
    let committed = false;
    const { impl } = stubFetch(
      importRoutes({
        [`${V1}/import-batches/b1`]: () => ({
          body: batch(committed ? "committed" : "validated", run(3, 2)),
        }),
        [`${V1}/import-batches/b1/commit`]: () => {
          committed = true;
          return {
            body: {
              batch: batch("committed", run(3, 2)),
              observations_created: 3,
              coverage_record_id: "c1",
              coverage_dates_without_rows: ["2026-02-03"],
            },
          };
        },
      }),
    );
    renderImport();
    await userEvent.click(await screen.findByLabelText(/I understand that 2 rejected rows/));
    await userEvent.click(screen.getByLabelText(/This file reports every sale of every product/));
    await userEvent.clear(screen.getByLabelText("To", { exact: true }));
    await userEvent.type(screen.getByLabelText("To", { exact: true }), "2026-02-01");
    await userEvent.click(screen.getByRole("button", { name: /^Commit 3 observations/ }));

    expect(await screen.findByRole("heading", { name: "Committed" })).toBeInTheDocument();
    // the summary survives the screen change: the claim and the days that became true zeros
    expect(await screen.findByText(/A completeness claim was recorded/)).toHaveTextContent("2026-02-03");
    const post = impl.mock.calls.find((c) => (c[0] as string).endsWith("/commit"));
    expect(JSON.parse((post?.[1] as RequestInit).body as string)).toEqual({
      validation_run: 1,
      accept_partial: true,
      coverage: { start_date: "2026-02-01", end_date: "2026-02-01" },
    });
  });

  it("shows the server's refusal with guidance, and stays on the review screen", async () => {
    stubFetch(
      importRoutes({
        [`${V1}/import-batches/b1`]: { body: batch("validated", run(3, 0)) },
        [`${V1}/import-batches/b1/commit`]: problem(409, "stale_validation_run", "A newer validation run exists"),
      }),
    );
    renderImport();
    await userEvent.click(await screen.findByRole("button", { name: /^Commit 3 observations/ }));
    expect(await screen.findByText(/The data changed since you reviewed it/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("stale_validation_run");
    expect(screen.getByRole("button", { name: /^Commit 3 observations/ })).toBeEnabled();
  });

  it("makes a committed batch withdrawable only with a reason", async () => {
    stubFetch(
      importRoutes({
        [`${V1}/import-batches/b1`]: { body: batch("committed", run(3, 0)) },
        [`${V1}/me`]: { body: { data_origin: "live" } },
      }),
    );
    renderImport();
    await userEvent.click(await screen.findByRole("button", { name: "Withdraw this batch…" }));
    const submit = screen.getByRole("button", { name: "Withdraw batch" });
    expect(submit).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/Reason \(required/), "Wrong store");
    expect(submit).toBeEnabled();
    expect(screen.getByText(/Nothing is deleted/)).toBeInTheDocument();
  });

  it("says a failed file is unusable as a whole and keeps the reason visible", async () => {
    stubFetch(
      importRoutes({
        [`${V1}/import-batches/b1`]: {
          body: batch("failed", { ...run(0, 0), outcome: "failed" }, { failure_code: "required_column_missing" }),
        },
      }),
    );
    renderImport();
    expect(await screen.findByText(/The whole file is unusable/)).toBeInTheDocument();
    expect(screen.getAllByText("required_column_missing").length).toBeGreaterThan(0);
  });
});

// ---------------------------------------------------------------- sign in and the shell

describe("sign-in and the demonstration label", () => {
  const me = (origin: string) => ({
    body: {
      subject: "ada@example.test",
      kind: "human",
      roles: ["analyst"],
      auth_method: "dev-token",
      tenant_id: "t1",
      tenant_name: origin === "demonstration" ? "Synthetic Demo Mart" : "Real Mart",
      data_origin: origin,
      server_time: "2026-02-10T08:00:00.000000Z",
      ingestion_limits: { max_file_bytes: 10485760, max_rows: 10000, max_columns: 200, max_cell_chars: 4096, max_blank_lines: 10000 },
    },
  });

  it("asks for a development token and says there is no production sign-in yet", () => {
    stubFetch({});
    window.history.pushState({}, "", "/");
    renderBare();
    expect(screen.getByText(/Development sign-in/)).toBeInTheDocument();
    expect(screen.getByText(/No production identity provider is connected yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled();
  });

  it("rejects a bad token without storing it or opening the workspace", async () => {
    stubFetch({ [`${V1}/me`]: problem(401, "invalid_credentials", "Authentication required") });
    renderBare();
    await userEvent.type(screen.getByLabelText("Authorization header value"), "Dev nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid_credentials");
    expect(getToken()).toBeNull();
    expect(screen.queryByTestId("origin-banner")).toBeNull();
  });

  it("stores only a token the server accepted, and strips a pasted 'Authorization:' prefix", async () => {
    const { impl } = stubFetch({
      [`${V1}/me`]: me("demonstration"),
      [`${V1}/stores`]: { body: [] },
      [`${V1}/catalog/summary`]: { body: {} },
    });
    renderBare();
    await userEvent.type(screen.getByLabelText("Authorization header value"), "Authorization: Dev good.token");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByTestId("origin-banner")).toHaveTextContent("DEMO · SYNTHETIC DATA");
    expect(getToken()).toBe("Dev good.token");
    // the page first asks whether demo access is on (it is not here), then checks the token
    const check = impl.mock.calls.find(([input]) => typeof input === "string" && input.endsWith(`${V1}/me`))?.[1] as RequestInit;
    expect((check.headers as Record<string, string>).Authorization).toBe("Dev good.token");
  });

  it("labels a live tenant as live, never as demonstration", async () => {
    setToken("Dev t");
    stubFetch({ [`${V1}/me`]: me("live"), [`${V1}/stores`]: { body: [] } });
    renderBare();
    expect(await screen.findByTestId("origin-banner")).toHaveTextContent("Live data");
    expect(screen.queryByText("DEMO · SYNTHETIC DATA")).toBeNull();
  });

  it("shows a clear error and a way out when the tenant is not provisioned", async () => {
    setToken("Dev t");
    stubFetch({ [`${V1}/me`]: problem(409, "tenant_not_provisioned", "This tenant has not been provisioned") });
    renderBare();
    expect(await screen.findByRole("alert")).toHaveTextContent("tenant_not_provisioned");
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(getToken()).toBeNull();
    });
  });

  it("shows the unreachable-server state with a retry", async () => {
    setToken("Dev t");
    const { vi } = await import("vitest");
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("down"))));
    renderBare();
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the server");
  });
});

import { render } from "@testing-library/react";

function renderBare() {
  return render(<App client={new QueryClient({ defaultOptions: { queries: { retry: false } } })} />);
}
