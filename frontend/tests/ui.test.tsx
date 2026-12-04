import { useQuery } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ApiError, api } from "../src/api/client";
import { QualityBar } from "../src/components/QualityBar";
import { DayStrip } from "../src/components/DayStrip";
import { OriginBanner } from "../src/components/Shell";
import {
  ErrorPanel,
  OriginBadge,
  ProvenanceBadge,
  QuantityCell,
  QueryState,
  StateBadge,
} from "../src/components/ui";
import type { DailySalesEntry } from "../src/api/types";
import { problem, renderApp, stubFetch } from "./helpers";

describe("QuantityCell: missing is never zero", () => {
  it("shows a missing day as unknown, with no digit", () => {
    renderApp(<QuantityCell status="missing" quantity={null} />);
    const cell = screen.getByText("unknown");
    expect(cell).toBeInTheDocument();
    expect(cell).toHaveAttribute("title", expect.stringContaining("not zero"));
    expect(cell.textContent).not.toMatch(/\d/);
  });

  it("treats a null quantity as unknown even if the status claims otherwise", () => {
    renderApp(<QuantityCell status="observed" quantity={null} />);
    expect(screen.getByText("unknown")).toBeInTheDocument();
  });

  it("labels a claimed-complete zero as a true zero", () => {
    renderApp(<QuantityCell status="observed_zero" quantity="0" />);
    expect(screen.getByText(/true zero/)).toBeInTheDocument();
  });

  it("shows an observed quantity exactly as the server sent it", () => {
    renderApp(<QuantityCell status="observed" quantity="999999999999999999.999999" />);
    expect(screen.getByText("999999999999999999.999999")).toBeInTheDocument();
  });
});

describe("QualityBar", () => {
  it("states observed, true zero and unknown separately with counts", () => {
    renderApp(<QualityBar counts={{ observed: 191, zero: 9, missing: 24 }} />);
    const bar = screen.getByRole("img");
    expect(bar).toHaveAccessibleName(
      "Of 224 product-days: 191 observed, 9 true zero, 24 unknown",
    );
    expect(screen.getByText(/Unknown \(missing\):/).parentElement).toHaveTextContent("24");
    expect(screen.getByText(/True zero/).parentElement).toHaveTextContent("9");
  });

  it("does not draw a segment for a category with no days", () => {
    const { container } = renderApp(<QualityBar counts={{ observed: 5, zero: 0, missing: 0 }} />);
    expect(container.querySelectorAll(".qseg")).toHaveLength(1);
  });

  it("says so when there is nothing to show instead of a bar of nothing", () => {
    renderApp(<QualityBar counts={{ observed: 0, zero: 0, missing: 0 }} />);
    expect(screen.getByText("No product-days in this view.")).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });
});

const day = (
  date: string,
  status: string,
  quantity: string | null,
  censoring = "no_inventory_evidence",
): DailySalesEntry => ({
  product_id: "00000000-0000-0000-0000-000000000001",
  business_date: date,
  status,
  quantity_base_qty: quantity,
  value_kind: status === "observed" ? "observed" : status === "observed_zero" ? "derived" : null,
  observation_count: 0,
  batch_ids: [],
  inventory_snapshots: 0,
  zero_on_hand_snapshots: censoring === "possibly_censored" ? 1 : 0,
  censoring,
});

describe("DayStrip", () => {
  const entries = [
    day("2026-02-01", "observed", "5"),
    day("2026-02-02", "observed_zero", "0"),
    day("2026-02-03", "missing", null),
    day("2026-02-04", "observed", "7", "possibly_censored"),
  ];

  it("gives every day a text label, so colour is never the only signal", () => {
    renderApp(<DayStrip entries={entries} />);
    expect(screen.getByLabelText("2026-02-01: 5 sold")).toBeInTheDocument();
    expect(screen.getByLabelText("2026-02-02: true zero")).toBeInTheDocument();
    expect(screen.getByLabelText("2026-02-03: unknown, no data")).toBeInTheDocument();
    expect(screen.getByLabelText(/2026-02-04: 7 sold; stockout evidence/)).toBeInTheDocument();
  });

  it("draws a missing day as '?' and never as a zero", () => {
    renderApp(<DayStrip entries={entries} />);
    const missing = screen.getByLabelText("2026-02-03: unknown, no data");
    expect(missing).toHaveTextContent("?");
    expect(missing).not.toHaveTextContent("0");
    expect(missing.className).toContain("cell-missing");
  });

  it("marks only the censored day", () => {
    const { container } = renderApp(<DayStrip entries={entries} />);
    expect(container.querySelectorAll("ul.strip .cell-flag")).toHaveLength(1);
  });

  it("offers the same facts as a table, with provenance", async () => {
    renderApp(<DayStrip entries={entries} />);
    await userEvent.click(screen.getByRole("button", { name: "Show as table" }));
    const row = (name: RegExp) => screen.getByRole("row", { name });
    expect(row(/2026-02-03/)).toHaveTextContent("unknown (missing)");
    expect(row(/2026-02-03/)).not.toHaveTextContent(/\b0\b/);
    expect(row(/2026-02-02/)).toHaveTextContent("true zero");
    expect(row(/2026-02-01/)).toHaveTextContent("observed");
    expect(row(/2026-02-04/)).toHaveTextContent("zero on hand counted");
  });
});

describe("labels", () => {
  it("OriginBadge distinguishes seeded demonstration batches from uploads", () => {
    renderApp(
      <>
        <OriginBadge origin="seed" />
        <OriginBadge origin="upload" />
      </>,
    );
    expect(screen.getByText("Demo (seeded)")).toBeInTheDocument();
    expect(screen.getByText("Uploaded")).toBeInTheDocument();
  });

  it("StateBadge explains each state in words", () => {
    renderApp(
      <>
        <StateBadge state="retracted" />
        <StateBadge state="validated" />
      </>,
    );
    expect(screen.getByText("Withdrawn (retracted)")).toBeInTheDocument();
    expect(screen.getByText("Validated, awaiting decision")).toBeInTheDocument();
  });

  it("ProvenanceBadge labels observed, derived and no value", () => {
    renderApp(
      <>
        <ProvenanceBadge kind="observed" />
        <ProvenanceBadge kind="derived" />
        <ProvenanceBadge kind={null} />
      </>,
    );
    expect(screen.getByText("observed")).toBeInTheDocument();
    expect(screen.getByText("derived")).toBeInTheDocument();
    expect(screen.getByText("no value")).toBeInTheDocument();
  });

  it("OriginBanner says DEMO · SYNTHETIC DATA or Live data, always", () => {
    const { unmount } = renderApp(<OriginBanner origin="demonstration" tenant="Synthetic Mart" />);
    expect(screen.getByTestId("origin-banner")).toHaveTextContent("DEMO · SYNTHETIC DATA");
    expect(screen.getByTestId("origin-banner")).toHaveTextContent("not a real retailer");
    unmount();
    renderApp(<OriginBanner origin="live" tenant="Real Mart" />);
    expect(screen.getByTestId("origin-banner")).toHaveTextContent("Live data");
    expect(screen.getByTestId("origin-banner")).not.toHaveTextContent("SYNTHETIC");
  });
});

describe("ErrorPanel", () => {
  it("shows the stable code and the support reference", () => {
    renderApp(
      <ErrorPanel error={new ApiError(409, "stale_validation_run", "Data changed", "Validate again.", "cid-9")} />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("stale_validation_run");
    expect(screen.getByRole("alert")).toHaveTextContent("cid-9");
    expect(screen.getByRole("alert")).toHaveTextContent("Validate again.");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull(); // not retryable
  });

  it("offers a retry only when the server says retrying can help", async () => {
    let retried = 0;
    renderApp(
      <ErrorPanel
        error={new ApiError(409, "transaction_conflict", "Conflict", undefined, "c", { retryable: true })}
        onRetry={() => {
          retried += 1;
        }}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retried).toBe(1);
  });

  it("handles an unknown error without crashing", () => {
    renderApp(<ErrorPanel error={new Error("boom")} />);
    expect(screen.getByRole("alert")).toHaveTextContent("boom");
  });
});

function Probe({ path, empty }: { path: string; empty?: (d: string[]) => boolean }) {
  const q = useQuery({ queryKey: [path], queryFn: () => api.get<string[]>(path) });
  return (
    <QueryState
      query={q}
      {...(empty ? { isEmpty: empty } : {})}
      empty={<p>nothing here</p>}
      label="Loading things"
    >
      {(d) => <ul>{d.map((x) => <li key={x}>{x}</li>)}</ul>}
    </QueryState>
  );
}

describe("QueryState covers loading, error, empty and loaded", () => {
  it("shows loading, then data", async () => {
    stubFetch({ "/things": { body: ["a", "b"] } });
    renderApp(<Probe path="/things" />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading things");
    expect(await screen.findByText("a")).toBeInTheDocument();
  });

  it("shows the empty state, not an empty list", async () => {
    stubFetch({ "/things": { body: [] } });
    renderApp(<Probe path="/things" empty={(d) => d.length === 0} />);
    expect(await screen.findByText("nothing here")).toBeInTheDocument();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("shows the server's problem when the request fails", async () => {
    stubFetch({ "/things": problem(500, "internal_error", "Internal server error") });
    renderApp(<Probe path="/things" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Internal server error");
    expect(alert).toHaveTextContent("internal_error");
    expect(alert).toHaveTextContent("cid-123");
  });

  it("reports an unreachable server as a network error", async () => {
    const { vi } = await import("vitest");
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    renderApp(<Probe path="/things" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Cannot reach the server");
    expect(alert).toHaveTextContent("network_error");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("keeps showing earlier data when a refresh fails (partial data), and says so", async () => {
    let fail = false;
    stubFetch({
      "/things": () => (fail ? problem(503, "database_unavailable", "Database unavailable") : { body: ["kept"] }),
    });
    const { client } = renderApp(<Probe path="/things" />);
    expect(await screen.findByText("kept")).toBeInTheDocument();
    fail = true;
    await client.refetchQueries();
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Database unavailable");
    });
    expect(screen.getByText("kept")).toBeInTheDocument(); // stale data stays visible
  });
});
