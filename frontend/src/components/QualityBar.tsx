import { percent } from "../lib/format";

export interface DayCounts {
  observed: number;
  zero: number;
  missing: number;
}

/** Proportions of product-days that are observed, true zero, or unknown (missing).
 * Missing is always its own labelled segment: it is never folded into zero or hidden. */
export function QualityBar({ counts }: { counts: DayCounts }) {
  const total = counts.observed + counts.zero + counts.missing;
  const segments = [
    { key: "observed", label: "Observed", n: counts.observed },
    { key: "zero", label: "True zero (claimed complete)", n: counts.zero },
    { key: "missing", label: "Unknown (missing)", n: counts.missing },
  ] as const;
  if (total === 0) {
    return <p className="muted">No product-days in this view.</p>;
  }
  return (
    <div>
      <div
        className="qbar"
        role="img"
        aria-label={`Of ${String(total)} product-days: ${String(counts.observed)} observed, ${String(counts.zero)} true zero, ${String(counts.missing)} unknown`}
      >
        {segments.map((s) =>
          s.n > 0 ? (
            <span key={s.key} className={`qseg qseg-${s.key}`} style={{ flexGrow: s.n }} />
          ) : null,
        )}
      </div>
      <ul className="qlegend">
        {segments.map((s) => (
          <li key={s.key}>
            <span className={`swatch qseg-${s.key}`} aria-hidden="true" />
            {s.label}: <strong>{s.n}</strong> <span className="muted">({percent(s.n, total)})</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
