import { useId } from "react";
import type { PreviewDay, PreviewHistoryDay } from "../api/types";
import { buildChart } from "../lib/forecast";

/** History and forecast on one time axis.
 *
 * - Sold days are filled dots joined by a line. The line breaks at every masked day.
 * - Zero days are hollow dots; a zero that comes only from a coverage claim is a hollow square.
 * - Missing days are a "?" below the axis, censored days a "⚠", pre-exposure days a "·". None
 *   of them is ever drawn at zero.
 * - The forecast is four nested bands (98, 90, 80 and 50 percent) and the median. The baseline
 *   median, when shown, is dashed.
 * The tables beside the chart carry every value as text; the chart adds shape, not numbers. */
export function ForecastChart({
  history,
  forecast,
  baseline,
  discrete,
  sku,
  tailExtrapolated,
}: {
  history: readonly PreviewHistoryDay[];
  forecast: readonly PreviewDay[];
  baseline?: readonly PreviewDay[] | null;
  discrete: boolean;
  sku: string;
  tailExtrapolated: boolean;
}) {
  const id = useId();
  const g = buildChart({ history, forecast, baseline: baseline ?? null, discrete });
  const markGlyph = { missing: "?", censored: "⚠", pre_exposure: "·" } as const;
  const masked = g.marks.length;
  return (
    <figure className="forecast-figure">
      <svg
        viewBox={`0 0 ${g.width} ${g.height}`}
        role="img"
        aria-labelledby={`${id}-title ${id}-desc`}
        className="forecast-chart"
      >
        <title id={`${id}-title`}>{`Sales history and forecast for ${sku}`}</title>
        <desc id={`${id}-desc`}>
          {`${g.points.length} days with data and ${masked} days left out (missing, out of stock ` +
            `or before the first sale), then ${forecast.length} forecast days shown as ` +
            `50, 80, 90 and 98 percent intervals around the median.`}
        </desc>
        {g.yTicks.map((t) => (
          <g key={`y${t.label}`}>
            <line x1={g.plot.left} x2={g.plot.right} y1={t.y} y2={t.y} className="grid" />
            <text x={g.plot.left - 6} y={t.y + 4} className="tick" textAnchor="end">
              {t.label}
            </text>
          </g>
        ))}
        {g.xTicks.map((t) => (
          <text key={`x${t.label}`} x={t.x} y={g.plot.bottom + 26} className="tick" textAnchor="middle">
            {t.label}
          </text>
        ))}
        <line
          x1={g.originX}
          x2={g.originX}
          y1={g.plot.top}
          y2={g.plot.bottom}
          className="origin-line"
        />
        <text
          x={g.originX > g.plot.right - 50 ? g.originX - 4 : g.originX + 4}
          y={g.plot.top + 10}
          className="tick"
          textAnchor={g.originX > g.plot.right - 50 ? "end" : "start"}
        >
          origin
        </text>
        {g.bands.map((b) => (
          <path
            key={b.nominal}
            d={b.path}
            className={`band band-${b.nominal}${b.nominal === "98" && tailExtrapolated ? " band-extrapolated" : ""}`}
            data-band={b.nominal}
          />
        ))}
        <path d={g.median} className="median" data-testid="forecast-median" />
        {g.baselineMedian ? <path d={g.baselineMedian} className="baseline-median" /> : null}
        {g.historySegments.map((d, i) => (
          <path key={`h${i}`} d={d} className="history-line" />
        ))}
        {g.points.map((p) =>
          p.kind === "zero_claimed" ? (
            <rect
              key={p.date}
              x={p.x - 3}
              y={p.y - 3}
              width={6}
              height={6}
              className="pt pt-zero-claimed"
              data-kind={p.kind}
            >
              <title>{p.label}</title>
            </rect>
          ) : (
            <circle key={p.date} cx={p.x} cy={p.y} r={3} className={`pt pt-${p.kind}`} data-kind={p.kind}>
              <title>{p.label}</title>
            </circle>
          ),
        )}
        {g.marks.map((m) => (
          <text
            key={m.date}
            x={m.x}
            y={g.plot.bottom + 12}
            className={`mark mark-${m.kind}`}
            textAnchor="middle"
            data-kind={m.kind}
          >
            {markGlyph[m.kind]}
            <title>{m.label}</title>
          </text>
        ))}
      </svg>
      <figcaption>
        <ul className="chart-legend">
          <li>
            <i className="lg lg-sold" aria-hidden="true" /> sold
          </li>
          <li>
            <i className="lg lg-zero" aria-hidden="true" /> zero sales
          </li>
          <li>
            <i className="lg lg-zero-claimed" aria-hidden="true" /> zero because the file claimed every sale
          </li>
          <li>
            <b aria-hidden="true">?</b> missing: unknown, not zero
          </li>
          <li>
            <b aria-hidden="true">⚠</b> zero stock counted: left out
          </li>
          <li>
            <b aria-hidden="true">·</b> before the first sale: left out
          </li>
          {forecast.length ? (
            <>
              <li>
                <i className="lg lg-bands" aria-hidden="true" /> estimated: 50 / 80 / 90 / 98%
                intervals
                {tailExtrapolated ? " (the 98% band reaches beyond what this much data supports)" : ""}
              </li>
              <li>
                <i className="lg lg-median" aria-hidden="true" /> estimated median
              </li>
            </>
          ) : null}
          {baseline?.length ? (
            <li>
              <i className="lg lg-baseline" aria-hidden="true" /> baseline median (estimated)
            </li>
          ) : null}
        </ul>
      </figcaption>
    </figure>
  );
}
