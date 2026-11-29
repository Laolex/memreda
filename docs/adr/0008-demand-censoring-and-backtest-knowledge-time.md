# ADR 0008: Sales versus demand, censoring treatment, and backtest knowledge time

Status: proposed (task 05 specification; not implemented)

## Context
Sales are an observation of demand and are a lower bound when stock runs out.
Ingestion flags a day `possibly_censored` only when an active snapshot that date
shows zero on hand. Most days will have no inventory evidence. Separately,
`recorded_at` is import time, so backfilled history is all "known" at one instant.

## Decisions
1. **Target is demand; training uses only days without a stockout flag.** Options:
   (A) use sales as demand, which is biased low on flagged days and is the
   "sales as demand" error the product rules forbid; (B) mask flagged days (chosen);
   (C) a censored likelihood that treats flagged sales as lower bounds, which is
   more efficient but needs a model per family and a defensible stockout time
   model that the data cannot support (snapshot time of day is a profile setting).
   B discards information but fabricates nothing and is simple to test (I-F8).
   Revisit C when inventory data is richer (D-F5).
2. **Absence of evidence is reported, not resolved.** `stockouts_undetectable`
   when at least half of the usable days lack inventory evidence. Evaluation
   separates `uncensored_confirmed` from `uncensored_unverified` so the effect of
   undetected stockouts is visible.
3. **All-zero series are not forecast.** An empirical forecast of zero has no
   uncertainty. The reason and data summary are stored and shown.
4. **Backtests are pseudo-out-of-sample in knowledge time (L-E1).** One `K_eval` is
   used. Real-time reconstruction is impossible on history imported in bulk, and
   late coverage claims make early days look more complete. Results are labelled
   optimistic on every screen and record. Forward scoring of stored forecasts is the
   only evidence free of this limitation.
5. **Metrics on `missing` actuals are excluded and counted; censored actuals are
   reported separately.** Nothing is scored as zero (I-E3, I-E4).

## Consequences
- Fewer usable days per series than raw availability.
- Systematic under-forecast remains possible where stockouts are undetected; the UI
  says so.
- A censored-likelihood model is a documented future option, not a v1 claim.

## Addendum, revision 2 (refinement pass)

- **Calendar preservation.** A masked day keeps its date. Deleting a missing day and
  renumbering moves lags and weekdays, so "mask equals delete" is withdrawn (I-F7).
- **Exposure, not age.** SKU introduction date and availability are not in the data.
  Exposure start is the first positive sale or positive snapshot (an upper bound on the
  introduction date). The earlier rule that trimmed days before the first sale *inside
  the window* is replaced by exposure evidence over all history, masking only covered
  zeros before it, with explicit flags and a `mask`/`keep` policy compared in backtests.
  `Product.created_at` is never used. A catalog `listed_from` attribute is an open
  decision (D-F17), not an assumption.
- **Three evidence classes.** A statistical rolling-origin (optimistic, any history),
  B knowledge-time replay (valid only where `recorded_at` tracks real arrival; refused
  otherwise, never silently downgraded), C prospective (stored forecasts scored later).
  A claims matrix states what each class can and cannot support (design §6.1).
- **Outcome taxonomy.** One precedence-ordered gate ladder gives each unforecast product
  a single reason (`cold_start`, `stale_history`, `censored_history`,
  `insufficient_history`, `no_demand_observed`, `model_ineligible`, `model_failure`,
  `unsupported_input`). Downstream consumers treat every such product as unknown demand.
