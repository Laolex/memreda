# Product: Memreda

Memreda is a retail decision-intelligence system for independent and mid-sized
grocery/FMCG retailers. The initial target market is Nigeria. Its internal engine
is called ORACLE.

## What ORACLE does

1. Ingests imperfect retail sales and inventory data.
2. Generates probabilistic demand forecasts.
3. Evaluates forecast accuracy and calibration.
4. Simulates inventory outcomes under uncertainty.
5. Optimizes replenishment under purchasing and operational constraints.
6. Presents explainable recommendations for human approval.
7. Records decisions in an append-only, verifiable history (the ledger).
8. Replays historical decisions and evaluates forecast outcomes.

## Non-negotiable product rules

- **Advisory only.** Memreda never places, transmits, or confirms purchase orders.
  No code path may call a supplier, marketplace, payment, or ordering API to
  execute a purchase. An "approved decision" is a recorded human judgement, not
  an order.
- **Human approval is a hard boundary.** A recommendation becomes an approved
  decision only through an explicit action by an authenticated human user. No
  timer, default, batch job, or model output may approve on a user's behalf.
- **Never fabricate observations.** Missing data stays missing. Estimated values
  are always labelled as estimates and never overwrite observed values.
- **Uncertainty is shown, not hidden.** Forecasts and simulated outcomes are
  presented as distributions or intervals, never as a single number without
  its uncertainty.
- **Explainability.** Each recommendation must show the inputs, constraints,
  and forecast distribution it depends on, plus the constraints that were
  binding.
- **Reproducibility.** Any historical recommendation can be reconstructed from
  the ledger and the versioned data it references.

## Market context: assumptions, not findings

No customer research has been done yet. The statements below are working
assumptions that shape early design. They must be validated with real retailers
before they are treated as requirements:

- Data arrives as CSV exports from heterogeneous POS systems, spreadsheets, or
  manually kept records, with inconsistent product naming and SKU codes.
- Data gaps are common, for example from POS downtime or missed uploads. Gaps
  must not be read as zero sales.
- Products are bought in packs or cartons and sold as units, so unit-of-measure
  conversion matters.
- Prices change often. Price history matters and current prices must not be
  back-filled into the past.
- Currency is NGN (minor unit: kobo). Default store timezone is `Africa/Lagos`
  (UTC+01:00, no daylight saving).
- Connectivity may be intermittent, so the UI should tolerate slow or failed
  uploads and allow retries without duplicating data.

## Out of scope (until explicitly specified)

- Autonomous ordering or supplier integration that executes orders.
- Pricing optimization and promotion planning.
- Payments, accounting, and point-of-sale functionality.
- Multi-currency.

## Claims policy

- Do not claim a feature exists unless it is implemented and covered by passing tests.
- Do not cite performance, accuracy, or business-impact numbers that have not
  been measured on identified data with a reproducible procedure.
- Synthetic test data must be labelled as synthetic everywhere it appears.
- A forecast accuracy or calibration statement must cite a stored backtest or live-score
  id on identified data. Backtest results state that they are optimistic with respect
  to data completeness (ADR 0008) and must name their evidence class (A, B, or C).
  Only class C (forward) scores support a claim about production accuracy. Claims about
  cold-start products, promotions, holidays, or business impact cannot be made from
  ORACLE evaluations. Until a policy version has evidence, every forecast it produces
  carries the flag `params_default_unvalidated`.
