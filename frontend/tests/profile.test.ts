import { describe, expect, it } from "vitest";

import { coverageBlockers, readProfile } from "../src/lib/profile";

const raw = {
  dataset_kind: "sales_daily",
  rows_total: 5,
  business_date_min: "2026-02-01",
  business_date_max: "2026-02-04",
  dates_with_rejected_rows: ["2026-02-02", "2026-02-03"],
  rejected_rows_without_date: 1,
  distinct_products: 2,
  zero_quantity_rows: 1,
  quantity_base_total: "12.5",
  revenue_minor_total: 120050,
  rows_with_revenue: 2,
  blank_lines_skipped: 3,
  duplicate_key_groups: 0,
  issues_by_code: { unknown_product: 2, bad: "x" },
};

describe("readProfile", () => {
  it("reads the server's quality profile into a typed shape", () => {
    const p = readProfile(raw);
    expect(p?.rowsTotal).toBe(5);
    expect(p?.quantityBaseTotal).toBe("12.5");
    expect(p?.issuesByCode).toEqual({ unknown_product: 2 }); // junk entries dropped
  });

  it("returns null, not invented zeros, when the profile is missing or malformed", () => {
    expect(readProfile(null)).toBeNull();
    expect(readProfile(undefined)).toBeNull();
    expect(readProfile("x")).toBeNull();
    expect(readProfile({})).toBeNull();
  });
});

describe("coverageBlockers", () => {
  const profile = readProfile(raw);
  if (!profile) throw new Error("fixture");

  it("explains rejected dates and undated rejected rows", () => {
    const reasons = coverageBlockers(profile, "2026-02-01", "2026-02-04");
    expect(reasons.join(" ")).toContain("2026-02-02, 2026-02-03");
    expect(reasons.join(" ")).toContain("no readable date");
  });

  it("ignores rejected dates outside the range", () => {
    const clean = { ...profile, rejectedRowsWithoutDate: 0 };
    expect(coverageBlockers(clean, "2026-02-04", "2026-02-10")).toEqual([]);
  });

  it("flags an inverted range", () => {
    const clean = { ...profile, rejectedRowsWithoutDate: 0, datesWithRejectedRows: [] };
    expect(coverageBlockers(clean, "2026-02-10", "2026-02-01")).toEqual([
      "The start date is after the end date.",
    ]);
  });
});
