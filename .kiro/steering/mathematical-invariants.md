# Mathematical and Operational Invariants

Each invariant must be enforced in code and checked by at least one test.
Property-based tests (Hypothesis) are preferred. A quantitative module may not
be implemented until its invariants are listed here and reviewed. IDs are
stable; do not renumber them.

## Data and provenance (I-D)

- **I-D1 Source immutability.** A stored SourceFile's bytes and its
  `content_sha256` never change. Re-hashing the stored bytes reproduces the hash.
  *Clarification (task 03A):* filesystem permissions (directories 0700, objects
  0400) are an accident guard, not the guarantee. The guarantee is the hash:
  validation and commit re-hash the stored bytes before using them and fail with
  `source_file_integrity_failure` (HTTP 500, nothing written) on a mismatch.
- **I-D2 Raw preservation.** Every RawRow's original cell text can be
  retrieved exactly. Canonical values never replace raw values.
- **I-D3 Traceability.** Every canonical observation references exactly one
  RawRow, or for `derived` values a non-empty set of RawRows. Following the
  reference leads to the SourceFile.
- **I-D4 No fabrication.** Ingestion never creates an observation for a
  (store, product, period) that has no supporting source row. The count of
  observations from a batch is at most the count of accepted rows.
- **I-D5 Missing ≠ zero.** A zero is reported only for an explicit zero row
  or a date inside a CoverageRecord. Any other absence is reported as `missing`.
- **I-D6 Provenance separation.** Tables in the `ingestion` schema contain only
  `observed` or `derived` values. Estimated values live in other schemas.
- **I-D7 Idempotency.** Importing the same file bytes with the same profile
  version for the same tenant and store again creates no new observations.
- **I-D8 Unit conversion exactness.** `base_qty = source_qty × factor`, done in
  `Decimal` with no rounding. A conversion composed with its inverse returns
  the original quantity exactly.
- **I-D9 Non-negativity.** Sold quantity ≥ 0 and on-hand quantity ≥ 0 in
  canonical observations. Returns are a separate signed type (not in the first
  spec) and are never netted silently into sales.
- **I-D10 Conservation through aggregation.** Summing derived daily totals
  over a period equals summing the underlying observed rows over the same
  period exactly.
- **I-D11 Bitemporal monotonicity.** Any query of observations "as known at
  time K" returns only rows with `recorded_at ≤ K`. The answer for a fixed K
  never changes after later imports. *Mechanism (ADR 0004):* knowledge times
  are strictly increasing per store, and reads take a shared per-store lock
  that waits for in-flight commits and retractions.
  *Clarification (task 03A):* `as_of` is a **logical ingestion time**, not the
  moment rows became visible. `recorded_at` is stamped under the store's
  exclusive lock, before the commit's transaction ends, so a commit becomes
  visible after its `recorded_at`. A reader waits for such a commit, then sees
  every batch with `recorded_at <= K`. K must be strictly earlier than the
  reader's own clock reading, so a commit that starts after the read is stamped
  at or after the reader's `now` and cannot change the answer. Precondition:
  the injected clock never runs backwards across application instances; a
  regression is absorbed by stamping `last + 1 microsecond` and logging.
- **I-D12 No double counting across granularity.** For one (store, product,
  business_date), active sales observations are either all daily totals or
  all receipt lines, never both. *Added 2026-11-17 (ADR 0004).*
- **I-D13 Coverage is never asserted over unknown data.** A coverage record
  exists only if no rejected row of its batch falls on (or has no readable)
  date in its range, no other active coverage overlaps it, and no other
  active batch has sales on those dates. *Added 2026-11-17.*
- **I-D14 Stock evidence, not inference.** A day is flagged
  `possibly_censored` iff an active inventory snapshot on that business date
  shows zero on hand. Ingestion never estimates demand or fills sales.
  *Added 2026-11-17.*
- **I-D15 Ambiguous duplicates are rejected.** If several rows of one file
  share an identity key, all of them are rejected; none is selected.
  *Added 2026-11-17.*
- **I-D16 Unambiguous encodings.** Composite identifiers (receipt line ids)
  and the canonical text hashed into `result_sha256` are injective: distinct
  inputs never share an encoding, whatever characters (delimiters, quotes,
  control characters) the source cells contain. Both are JSON arrays; no
  delimiter-joined strings. The hash is deterministic across processes.
  *Added 2026-11-18 (task 03A).*
- **I-D17 Validation is total and bounded.** For any file within the byte limit,
  validation returns an outcome for every row and never raises: oversized or
  over-precise numbers, unrepresentable dates and malformed text produce
  explicit issue codes. Representability is decided from digit structure, not
  from a decimal context; exact arithmetic is never rounded (I-D8). Memory and
  issue volume do not grow with the number of blank lines: runs are
  aggregated, at most 100 are itemized, and more than `ingest_max_blank_lines`
  fails the file. *Added 2026-11-18 (task 03A).*
- **I-D18 Quality accounting never turns unknown into zero.** In any data-quality
  summary, for every product and in total,
  `observed_days + observed_zero_days + missing_days = product_days`, and a
  `missing` day contributes no quantity (not even 0) to any total. A day is
  `observed_zero` only inside an active coverage claim (I-D5, I-D13). Summaries
  are computed with the same fold as the daily-sales read, as of a knowledge
  time. *Added 2026-11-18 (task 04).*
- **I-D19 Demonstration data is labelled and isolated.** A tenant is `live` or
  `demonstration` (`core.tenant.data_origin`); the application role cannot change it.
  A batch with `origin = 'seed'` can exist only in a demonstration tenant (database
  trigger), so seeded data can never be mixed into a live tenant. Every API
  response and screen that shows tenant data carries that label. *Added
  2026-11-18 (task 04).*

## Forecasting (I-F)

- **I-F1 No leakage.** A forecast with origin `t` and knowledge cutoff `K` uses
  only observations with `business_date ≤ t` **and** `recorded_at ≤ K`, and
  only features known at `t`. The test: perturbing any observation after the
  cutoff leaves the forecast bitwise unchanged.
- **I-F2 Quantile monotonicity.** For quantile levels `p1 < p2`, `Q(p1) ≤ Q(p2)`.
- **I-F3 Support.** All demand quantiles are ≥ 0.
- **I-F4 Determinism.** The same inputs, config, code version, and seed produce
  identical outputs (bitwise on one platform fingerprint; see I-F12).
- **I-F5 Explicit uncertainty.** Every stored forecast has a full quantile set.
  A point forecast cannot be stored without its distribution.
- **I-F6 Immutability.** Forecast rows are never updated or deleted. The
  application role has INSERT and SELECT only on `forecasting` tables. Scoring and
  backtesting write only to `evaluation` tables.
- **I-F7 Calendar-preserving missing data.** Every date of a training window keeps
  its calendar position and has a state (usable, or masked as missing, censored, or
  pre-exposure). No operation removes a date, compresses the time axis, changes a lag,
  shifts a weekday, alters seasonal phase, or changes target alignment. A masked day
  is never given a number, never counted in a sample size, never interpolated. Models
  see usable values only with their dates. Equivalent representations of the same
  calendar series (dense with a mask, sparse dated list) give bitwise-identical
  output. Translating every date (history, origin, targets) by an integer number of
  days leaves all quantiles unchanged. Deleting a masked date and renumbering
  positions is **not** an equivalent representation; code that does so is a defect and
  changes the output of every model that uses lags, weekdays, or calendar weights on a
  gapped series. Replacing a missing day by an observed
  zero changes the input hash.
- **I-F8 Censoring exclusion.** A `possibly_censored` day contributes to no
  estimate. Changing its quantity leaves the forecast bitwise unchanged.
- **I-F9 Integer support.** For a discrete base unit (`each`) every quantile, window
  quantile, and sample is a nonnegative integer. The mean need not be.
- **I-F10 Aggregation.** A window mean equals the sum of its daily means (analytic).
  Window quantiles are quantiles of cumulative samples drawn from the model's joint
  predictive, never sums of daily quantiles. A window of one day equals the daily
  marginal within Monte Carlo tolerance.
- **I-F11 Eligibility and fallback.** A model never runs when ineligible. Every
  attempted model and its reason is recorded. A forecast never silently differs from
  the requested model.
- **I-F12 Order independence and seeded streams.** A series' output depends only on
  its own series, config, code, platform fingerprint, and a seed derived from
  `(run_seed, store, product, role)`. It does not depend on other series or on
  processing order. Across platform fingerprints, replay agrees within a stated
  tolerance rather than bitwise.
- **I-F13 Totality.** For any valid training series a model returns a valid result
  or a typed failure. It never raises, and never emits NaN or infinity.
- **I-F14 Provenance completeness.** Every stored series result has an input hash,
  config hash, code version, platform fingerprint, `as_of`, and seed. Re-reading the
  same `as_of` reproduces the input hash.
- **I-F15 Estimated labelling.** Every forecast value has `value_kind = 'estimated'`,
  enforced by a database constraint.
- **I-F16 Completed origin.** The origin date is earlier than the store-local
  current date, and `as_of` is strictly earlier than now.
- **I-F17 Window dependence is stated.** Every window distribution records the
  method and dependence assumption used to derive it.
- **I-F18 Run completeness.** For a run requesting `n` distinct (store, product)
  pairs there are exactly `n` primary results, each `produced` or `not_produced`, and
  a baseline result for each produced primary. No requested product silently
  disappears and none is added.
- **I-F19 Window consistency.** Window quantiles are nondecreasing in the window length
  `k`, and a window does not change when the requested horizon grows. Windows are
  running sums along common sample paths.
- **I-F20 Exposure honesty.** SKU age is never inferred or fabricated.
  `exposure_start` comes only from positive sales or positive on-hand snapshots, its
  basis is stored, and only covered zero days before it are masked as pre-exposure.
  A product with positive evidence before the window has nothing masked.
- **I-F21 Outcome taxonomy.** A `not_produced` result has exactly one reason code
  chosen by the gate ladder (first match wins), stores every condition that held, and
  has no distribution rows. Only `produced` results have distributions.
- **I-F22 Preview equivalence.** A preview writes nothing. Repeating it with the same
  `as_of` returns the same `content_sha256`, and a later persisted run of the same
  request carries the same value.

## Evaluation (I-E)

- **I-E1 Rolling origin.** In backtests, each fold's training window ends
  strictly before its evaluation window starts. Folds are ordered in time and
  never shuffled.
- **I-E2 Metric correctness.** Pinball loss ≥ 0 and is 0 only when the
  forecast is perfect. CRPS ≥ 0. Empirical interval coverage is in [0, 1].
- **I-E3 Missing actuals.** Periods with `missing` actuals are excluded from
  metrics and counted. They are never scored as zero.
- **I-E4 Censoring.** Periods flagged as censored are reported separately from
  uncensored periods.
- **I-E5 Evaluation does not mutate or leak.** Backtest fold forecasts are
  unchanged when any observation after the fold origin is perturbed. Evaluation
  never updates a stored forecast.
- **I-E6 Undefined is not zero.** A metric with a zero denominator (WAPE, relative
  bias, wQL with zero actuals; MASE with zero scale or too few pairs) is `null` with a
  reason code. It is never 0, infinity, or NaN.
- **I-E7 Pooled aggregation.** Cross-series aggregates are ratios of sums. A mean of
  per-series ratios is reported only under its own label.
- **I-E8 Proper scoring.** Under a known generating process, the true quantile
  function has expected pinball loss no greater than any perturbed forecast, within
  stated Monte Carlo tolerance.
- **I-E9 Comparability.** A model and its baseline are compared on the identical set
  of (series, origin, target date). Ineligible cases are counted per model.
- **I-E10 Strata partition.** Every target day is in exactly one of
  `uncensored_confirmed`, `uncensored_unverified`, `censored`, `missing`, and the
  stratum counts sum to the total.
- **I-E11 Evidence class.** Every backtest and score carries an evidence class (A
  statistical rolling-origin, B knowledge-time replay, C prospective). A class B request
  is never answered with class A results; an origin whose knowledge time cannot be
  reconstructed is excluded and counted. No class A result is presented as expected
  production error.

## Simulation (I-S)

- **I-S1 Stock balance.** For every simulated period:
  `on_hand_end = on_hand_start + received − fulfilled − wasted`, and
  `fulfilled = min(demand, on_hand_start + received)` (or as defined by the
  chosen fulfilment policy).
- **I-S2 Bounds.** `0 ≤ fulfilled ≤ demand`. `on_hand ≥ 0` unless backorders are
  explicitly modelled. `0 ≤ fill_rate ≤ 1`.
- **I-S3 Seeded reproducibility.** The same seed produces the same paths.
- **I-S4 Convergence reporting.** Each simulated metric is reported with a
  Monte Carlo standard error or interval.

## Optimization (I-O)

- **I-O1 Feasibility.** Every returned solution satisfies every constraint in
  its ConstraintSet. A test verifies this independently of the solver.
- **I-O2 Explicit constraints.** Each constraint is a named, serializable
  object with a pure `is_satisfied(solution) -> bool` and `slack(solution)`.
  No constraint may exist only inside solver code.
- **I-O3 Integrality and packs.** Order quantities are non-negative integers in
  pack units. Base quantity equals packs times pack size.
- **I-O4 Infeasibility is a result.** An infeasible problem returns status
  `infeasible` with diagnostic information. It is never relaxed silently.
- **I-O5 Budget.** `Σ cost_i × qty_i ≤ budget` in integer minor units.

## Recommendation and ledger (I-L)

- **I-L1 Approval boundary.** A Recommendation reaches an approved state only
  through a Decision whose actor is an authenticated human user. No system
  actor may approve.
- **I-L2 Advisory.** No module calls an external ordering or purchasing API.
- **I-L3 Append-only.** Ledger rows are never updated or deleted. The database
  role used by the application has no UPDATE or DELETE privilege on the ledger,
  and a trigger rejects UPDATE, DELETE and TRUNCATE for every role (ADR 0002).
- **I-L4 Hash chain.** `entry_hash = SHA-256(prev_hash ‖ canonical_json(payload))`.
  Verifying the chain from genesis detects any modification.
  *Clarification (ADR 0001, 2026-11-16):* the hashed "payload" is the entry
  envelope `{payload, payload_type, recorded_at, sequence, subject_id,
  tenant_id}`, so a change to any of those fields is detected, not only a
  change to the business payload. Chains are per tenant; genesis `prev_hash`
  is 64 zeros. Canonical JSON rejects floats.
- **I-L6 Atomic decision record.** A Decision and its ledger entry are written
  in one transaction: either both exist or neither does (ADR 0001).
- **I-L5 Replayability.** A ledger entry references input batch IDs, the
  knowledge cutoff, config hashes, code version, and seeds. Together these are
  sufficient to recompute the recommendation within a documented tolerance
  (exact for deterministic stages).
