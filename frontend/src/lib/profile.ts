/** The per-run quality profile arrives as free-form JSON. This reads it defensively into a
 * typed shape and returns null (never a made-up default) when it is not there. */

export interface RunProfile {
  datasetKind: string;
  rowsTotal: number;
  businessDateMin: string | null;
  businessDateMax: string | null;
  datesWithRejectedRows: string[];
  rejectedRowsWithoutDate: number;
  distinctProducts: number;
  zeroQuantityRows: number;
  quantityBaseTotal: string;
  revenueMinorTotal: number;
  rowsWithRevenue: number;
  blankLinesSkipped: number;
  duplicateKeyGroups: number;
  issuesByCode: Record<string, number>;
}

const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown): number => (typeof v === "number" ? v : 0);

export function readProfile(raw: unknown): RunProfile | null {
  if (typeof raw !== "object" || raw === null) return null;
  const p = raw as Record<string, unknown>;
  if (typeof p.rows_total !== "number") return null;
  const byCode: Record<string, number> = {};
  if (typeof p.issues_by_code === "object" && p.issues_by_code !== null) {
    for (const [k, v] of Object.entries(p.issues_by_code)) if (typeof v === "number") byCode[k] = v;
  }
  return {
    datasetKind: str(p.dataset_kind) ?? "",
    rowsTotal: p.rows_total,
    businessDateMin: str(p.business_date_min),
    businessDateMax: str(p.business_date_max),
    datesWithRejectedRows: Array.isArray(p.dates_with_rejected_rows)
      ? p.dates_with_rejected_rows.filter((d): d is string => typeof d === "string")
      : [],
    rejectedRowsWithoutDate: num(p.rejected_rows_without_date),
    distinctProducts: num(p.distinct_products),
    zeroQuantityRows: num(p.zero_quantity_rows),
    quantityBaseTotal: str(p.quantity_base_total) ?? "0",
    revenueMinorTotal: num(p.revenue_minor_total),
    rowsWithRevenue: num(p.rows_with_revenue),
    blankLinesSkipped: num(p.blank_lines_skipped),
    duplicateKeyGroups: num(p.duplicate_key_groups),
    issuesByCode: byCode,
  };
}

/** Why a completeness claim over [start, end] would be refused, judged from the profile.
 * The server is the authority and re-checks; this only explains early. */
export function coverageBlockers(
  profile: RunProfile,
  start: string,
  end: string,
): string[] {
  const reasons: string[] = [];
  if (profile.rejectedRowsWithoutDate > 0) {
    reasons.push(
      `${String(profile.rejectedRowsWithoutDate)} rejected row(s) have no readable date, so no date can be called complete.`,
    );
  }
  const blocked = profile.datesWithRejectedRows.filter((d) => d >= start && d <= end);
  if (blocked.length > 0) {
    reasons.push(
      `Rejected rows fall on ${blocked.slice(0, 5).join(", ")}${blocked.length > 5 ? ` and ${String(blocked.length - 5)} more` : ""}; those dates are not complete.`,
    );
  }
  if (start !== "" && end !== "" && start > end) reasons.push("The start date is after the end date.");
  return reasons;
}
