import { useState } from "react";

import type { DailySalesEntry } from "../api/types";
import { Badge, ProvenanceBadge, QuantityCell } from "./ui";

const LABEL: Record<string, string> = {
  observed: "observed",
  observed_zero: "true zero",
  missing: "unknown (missing)",
};

function describe(e: DailySalesEntry): string {
  const censored = e.censoring === "possibly_censored" ? "; stockout evidence that day" : "";
  if (e.status === "missing") return `${e.business_date}: unknown, no data${censored}`;
  if (e.status === "observed_zero") return `${e.business_date}: true zero${censored}`;
  return `${e.business_date}: ${e.quantity_base_qty ?? "?"} sold${censored}`;
}

/** One cell per day. Observed days are filled, true zeros show "0" in an outline, missing days
 * are hatched with "?". A marker shows possible stockout censoring. Colour is never the only
 * signal: every cell has text, a tooltip and an accessible label. */
export function DayStrip({ entries }: { entries: readonly DailySalesEntry[] }) {
  const [asTable, setAsTable] = useState(false);
  return (
    <div>
      <div className="strip-legend">
        <span>
          <i className="cell cell-observed" aria-hidden="true" /> observed
        </span>
        <span>
          <i className="cell cell-zero" aria-hidden="true">
            0
          </i>{" "}
          true zero (claimed complete)
        </span>
        <span>
          <i className="cell cell-missing" aria-hidden="true">
            ?
          </i>{" "}
          unknown, not zero
        </span>
        <span>
          <i className="legend-flag" aria-hidden="true">
            ⚠
          </i>{" "}
          zero stock counted that day: sales may understate demand
        </span>
        <button
          type="button"
          className="link"
          onClick={() => {
            setAsTable((v) => !v);
          }}
        >
          {asTable ? "Show as strip" : "Show as table"}
        </button>
      </div>
      {asTable ? (
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Status</th>
              <th className="num">Sold (base units)</th>
              <th>Provenance</th>
              <th>Stock evidence</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.business_date}>
                <td>{e.business_date}</td>
                <td>{LABEL[e.status] ?? e.status}</td>
                <td className="num">
                  <QuantityCell status={e.status} quantity={e.quantity_base_qty} />
                </td>
                <td>
                  <ProvenanceBadge kind={e.value_kind} />
                </td>
                <td>
                  {e.censoring === "possibly_censored" ? (
                    <Badge tone="warn">zero on hand counted</Badge>
                  ) : e.censoring === "no_stockout_observed" ? (
                    "counted, stock present"
                  ) : (
                    "no stock count"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <ul className="strip" aria-label="Days">
          {entries.map((e) => (
            <li
              key={e.business_date}
              className={`cell cell-${e.status === "observed_zero" ? "zero" : e.status}`}
              title={describe(e)}
              aria-label={describe(e)}
            >
              {e.status === "observed_zero" ? "0" : e.status === "missing" ? "?" : (
                <span className="day-num">{e.business_date.slice(8)}</span>
              )}
              {e.censoring === "possibly_censored" ? <b className="cell-flag">⚠</b> : null}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
