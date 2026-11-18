import { useState } from "react";
import { Link } from "react-router-dom";

import { useIssueCodes, useIssues, useRawRow } from "../api/hooks";
import type { Issue, IssueCode } from "../api/types";
import { visibleWhitespace } from "../lib/format";
import { Badge, Empty, ErrorPanel, Loading, QueryState } from "./ui";

const SEVERITY_TONE = { error: "bad", warning: "warn", info: "info" } as const;

function tone(severity: string): "bad" | "warn" | "info" {
  return severity === "error" || severity === "warning" ? SEVERITY_TONE[severity] : "info";
}

/** What rejected means, said once and plainly, because it is the question a reviewer has. */
export function severityMeaning(severity: string): string {
  if (severity === "error") return "Row rejected: it will not be imported.";
  if (severity === "warning") return "Row accepted, but flagged for your attention.";
  return "Row accepted. For information.";
}

function SourceRow({ batchId, line }: { batchId: string; line: number }) {
  const row = useRawRow(batchId, line);
  if (row.isPending) return <Loading label="Loading source row" />;
  if (row.isError) return <ErrorPanel error={row.error} />;
  const { header, cells } = row.data;
  return (
    <table className="source-row" aria-label={`Source row at line ${String(line)}`}>
      <thead>
        <tr>
          {cells.map((_, i) => (
            <th key={i}>{header?.[i] ?? `column ${String(i + 1)}`}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        <tr>
          {cells.map((cell, i) => (
            <td key={i}>
              <code>{cell === "" ? "(empty)" : visibleWhitespace(cell)}</code>
            </td>
          ))}
        </tr>
      </tbody>
    </table>
  );
}

function IssueRow({
  issue,
  batchId,
  info,
}: {
  issue: Issue;
  batchId: string;
  info: IssueCode | undefined;
}) {
  const [open, setOpen] = useState(false);
  const conflicting = issue.details.conflicting_batch_id;
  return (
    <>
      <tr data-severity={issue.severity}>
        <td className="num">{issue.line_number ?? "—"}</td>
        <td>{issue.column ?? "—"}</td>
        <td>
          {issue.raw_value === null ? (
            <span className="muted">—</span>
          ) : (
            <code className="raw">{issue.raw_value === "" ? "(empty)" : visibleWhitespace(issue.raw_value)}</code>
          )}
        </td>
        <td>
          <Badge tone={tone(issue.severity)} title={severityMeaning(issue.severity)}>
            {issue.severity}
          </Badge>{" "}
          <strong>{info?.title ?? issue.code}</strong>
          <div className="muted">
            <code>{issue.code}</code> · {issue.message}
          </div>
          {typeof conflicting === "string" ? (
            <div>
              Conflicts with <Link to={`/history/${conflicting}`}>another batch</Link>.
            </div>
          ) : null}
        </td>
        <td>
          <button
            type="button"
            className="link"
            aria-expanded={open}
            onClick={() => {
              setOpen((v) => !v);
            }}
          >
            {open ? "Hide" : "Explain"}
          </button>
        </td>
      </tr>
      {open ? (
        <tr className="detail-row">
          <td colSpan={5}>
            {info ? (
              <>
                <p>
                  <strong>What this means.</strong> {info.meaning}
                </p>
                <p>
                  <strong>What to do.</strong> {info.remedy}
                </p>
                <p className="muted">
                  {info.level === "file"
                    ? "This problem affects the whole file: no row can be imported."
                    : severityMeaning(issue.severity)}
                </p>
              </>
            ) : null}
            {issue.line_number !== null ? (
              <>
                <p>
                  <strong>Source row</strong> (line {issue.line_number}, exactly as stored):
                </p>
                <SourceRow batchId={batchId} line={issue.line_number} />
              </>
            ) : null}
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** The validation issues of one run, filterable and paged. Defaults to errors so rejected
 * rows are what a reviewer sees first. */
export function IssueTable({
  batchId,
  run,
  codesPresent,
}: {
  batchId: string;
  run: number;
  codesPresent: readonly string[];
}) {
  const [severity, setSeverity] = useState("error");
  const [code, setCode] = useState("");
  const [trail, setTrail] = useState<number[]>([]); // "after" cursors of earlier pages
  const after = trail.at(-1);
  const issues = useIssues(batchId, run, severity, code, after);
  const catalogue = useIssueCodes();

  function reset() {
    setTrail([]);
  }

  return (
    <div>
      <div className="filters">
        <label>
          Show
          <select
            value={severity}
            onChange={(e) => {
              setSeverity(e.target.value);
              reset();
            }}
          >
            <option value="error">Rejected rows and file errors</option>
            <option value="warning">Warnings</option>
            <option value="info">Information</option>
            <option value="">Everything</option>
          </select>
        </label>
        <label>
          Reason
          <select
            value={code}
            onChange={(e) => {
              setCode(e.target.value);
              reset();
            }}
          >
            <option value="">All reasons</option>
            {codesPresent.map((c) => (
              <option key={c} value={c}>
                {catalogue.data?.find((x) => x.code === c)?.title ?? c}
              </option>
            ))}
          </select>
        </label>
      </div>
      <QueryState
        query={issues}
        label="Loading issues"
        isEmpty={(p) => p.issues.length === 0}
        empty={
          <Empty title="Nothing to show with these filters">
            {severity === "error"
              ? "No row or file errors were found in this run."
              : "Try another filter."}
          </Empty>
        }
      >
        {(page) => (
          <>
            <table className="issues">
              <thead>
                <tr>
                  <th className="num">Line</th>
                  <th>Column</th>
                  <th>Value in file</th>
                  <th>Reason</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {page.issues.map((issue) => (
                  <IssueRow
                    key={issue.ordinal}
                    issue={issue}
                    batchId={batchId}
                    info={catalogue.data?.find((c) => c.code === issue.code)}
                  />
                ))}
              </tbody>
            </table>
            <div className="pager">
              <button
                type="button"
                disabled={trail.length === 0}
                onClick={() => {
                  setTrail((t) => t.slice(0, -1));
                }}
              >
                Previous
              </button>
              <span className="muted">Page {trail.length + 1}</span>
              <button
                type="button"
                disabled={page.next_after === null}
                onClick={() => {
                  if (page.next_after !== null) {
                    const next = page.next_after;
                    setTrail((t) => [...t, next]);
                  }
                }}
              >
                Next
              </button>
            </div>
          </>
        )}
      </QueryState>
    </div>
  );
}
