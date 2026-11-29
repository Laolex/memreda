# Requirements: ORACLE Probabilistic Forecasting

Status: specification only. Nothing in this document is implemented.
Grounding: every statement about existing behaviour was checked against the
repository at commit `19d1f9b` (see design.md §2). Invariants: I-F1 to I-F5 and
I-E1 to I-E4 (existing), I-F6 to I-F22 and I-E5 to I-E11 (new, added to
`.kiro/steering/mathematical-invariants.md`). Revision 2 (refinement pass) changed R3 to R7,
R10, R14, added R21 and R22, and is logged in design §0.

## Introduction

ORACLE forecasts, per store and product, a probability distribution of
daily demand for the next H business days, from validated retail history
read through the existing as-of daily-sales read model. It stores each forecast
immutably with its provenance, scores forecasts against later actuals without
changing them, and exposes them to a Forecast Explorer. The first deliverable is a
stateless **preview** (compute on request, nothing stored, full provenance by content
hash) so a usable forecast exists before persistence does.

ORACLE does not order, optimize, simulate, or recommend. It produces
`estimated` values only, always as distributions.

### In scope (v1)

- Daily granularity, one store and one product per series, horizon 1..28 days.
- Models: seasonal naïve and historical-mean baselines, naïve, a Beta–negative-binomial
  (Gamma–Poisson hierarchy) model, and a probabilistic TSB-style intermittent model.
- Rolling-origin backtests and scoring of stored forecasts against actuals.
- Forecast and evaluation persistence, HTTP API, and the Forecast Explorer
  contract (UI built in a later task).

### Out of scope (v1)

- ETS, Croston, SBA as shipped models (see design §4.1 for the decision and
  the entry gate). ARIMA, ML models, LLM-generated forecasts.
- Exogenous drivers: price, promotions, holidays, weather. No such data exists
  in the repository.
- Cross-product pooling or hierarchies (the catalog has no category field).
- Inventory simulation, optimization, recommendation, ledger writes.
- Background jobs and scheduled runs.
- Any accuracy claim before backtest evidence exists.

### Glossary

Terms follow `.kiro/steering/domain-model.md`. New terms are added there.

- **Origin** `t`: the last business date whose data a forecast may use. A
  completed local business date of the store.
- **Cutoff** `K`: the knowledge time (`as_of`) at which data is read.
- **Target date** `t+h`, **horizon step** `h` in `1..H`.
- **Usable day**: a business date with status `observed` or `observed_zero`,
  censoring flag other than `possibly_censored`, and not before `exposure_start`.
- **Masked day**: a date that stays in the series with state `masked_missing`,
  `masked_censored`, or `masked_pre_exposure`. Masked days are never zero, never
  interpolated, and never removed from the calendar.
- **Calendar-indexed series**: a series whose positions are dates. Lags, weekdays,
  and target alignment are functions of dates.
- **Exposure start**: the earliest date with evidence the product was sellable (first
  positive sale or positive snapshot). An upper bound on the introduction date, which
  is not known.
- **Evidence class**: A statistical rolling-origin, B knowledge-time replay, C
  prospective.
- **Series**: the ordered training window for one (store, product).
- **Demand**: sales that would occur with no stock limit. Never observed.
  The forecast target.
- **Role**: `primary` (the policy's model) or `baseline` (seasonal naïve, or
  historical mean when seasonal naïve is ineligible).

---

## Requirement 1: Forecast target and horizon

**User story:** As an analyst, I want a forecast of demand for each of the next
days, so that later modules can reason about lead-time demand.

### Acceptance criteria

1. THE target SHALL be daily demand in the product's base unit
   (`*_base_qty`, `Decimal`) for each target date `t+1 .. t+H`.
2. `H` SHALL be an integer in `1..28`; the default is 14. Requests outside the
   range SHALL be rejected with 422 `invalid_horizon`.
3. THE system SHALL NOT call any value "demand" unless it is a forecast. Sales
   observations keep the name sales (domain-model naming rule).
4. Every forecast value SHALL carry `value_kind = 'estimated'` (I-F15).
5. FOR a product whose base unit is `each`, forecast support SHALL be the
   nonnegative integers. FOR `kg`, `g`, `litre`, `ml` it SHALL be the
   nonnegative reals (I-F9).

## Requirement 2: Origin and knowledge cutoff

### Acceptance criteria

1. WHEN a run is requested, THE system SHALL require `origin_date` to be earlier
   than the store-local current date (a completed business day) and SHALL reject
   otherwise with 422 `origin_not_completed` (I-F16).
2. THE system SHALL resolve the cutoff `K` exactly as `GET /daily-sales` does
   (strictly earlier than now; default is the latest instant before now) and
   SHALL read all data of the run at that single `K`.
3. A forecast SHALL use only observations with `business_date <= origin_date`
   and `recorded_at <= K`, and only features known at the origin (I-F1). The only
   derived feature in v1 is the weekday of a target date, which is a function of
   the date.
4. THE system SHALL store `origin_date`, `K` (`as_of`), and the resolved clock
   instant of generation.
5. THE training series passed to a model SHALL be constructed so that it cannot
   contain a date after `origin_date` (type-level check, not only a filter).

## Requirement 3: Eligible training observations

### Acceptance criteria

1. THE only input SHALL be the daily-sales as-of read model for the product and
   store, over the window `[origin_date - W + 1, origin_date]`, `W` default 182,
   at most 366 in v1.
2. Each date SHALL be classified using the existing statuses:
   `observed` and `observed_zero` are values; `missing` is masked.
3. Dates flagged `possibly_censored` SHALL be masked (R5).
4. Quantities SHALL be read as exact `Decimal`; conversion to float happens only
   inside a model kernel.
5. THE system SHALL NOT infer SKU age or introduction date. It SHALL derive
   `exposure_start` only from sales and positive inventory snapshots (design §3.3) and
   store `exposure_basis` (`all_history` or `window_only`). Covered zero days before
   `exposure_start` SHALL be masked (`masked_pre_exposure`) under policy `mask`
   (default) and kept under `keep`. `Product.created_at` SHALL NOT be used. The
   count masked is stored and flagged `leading_days_masked`, with
   `exposure_unestablished`; `window_only` evidence sets the degraded flag
   `exposure_window_only` (D-F2, D-F17).
6. THE system SHALL NOT read inventory quantities as a forecast feature in v1.
   Inventory snapshots are used only through the censoring flag.
7. THE system SHALL NOT use `revenue_minor` or `unit_price_minor`, because no
   price history or future price exists (product.md: prices change often and
   current prices must not be back-filled).

## Requirement 4: Missing data

### Acceptance criteria

1. A `missing` day SHALL NOT be treated as zero, imputed, interpolated, or
   counted in any sample size (I-F7).
2. **Calendar preservation.** A missing, censored, or pre-exposure observation SHALL
   remain attached to its calendar date. No operation SHALL remove a date, compress
   the time axis, change a lag, shift a weekday, alter seasonal phase, or change the
   alignment of target dates. Models SHALL see usable values only together with their
   dates. Equivalent representations of one calendar series (dense with mask, sparse
   dated list) SHALL give identical output (I-F7).
3. A model that needs a regular grid SHALL treat a masked date as a prediction step
   without an update, with weights that depend on calendar distance. No model may
   fill a masked day with a number.
4. THE system SHALL store counts per day state (usable positive, usable zero,
   masked missing, masked censored, masked pre-exposure) and the share of zeros that
   come from a coverage claim rather than an explicit zero row.
5. Outcomes for insufficient or stale data SHALL follow the gate ladder of R21.
   `recent_gap` SHALL be flagged when some of the last 7 dates are masked.

## Requirement 5: Stockout censoring

### Acceptance criteria

1. THE forecast target is demand, and sales on a censored day are only a lower
   bound on demand. THE system SHALL exclude `possibly_censored` days from every
   estimate (level, dispersion, occurrence probability, size distribution,
   residuals) (I-F8). ADR 0008 records this choice and the alternatives.
2. THE system SHALL store the number of excluded censored days and SHALL flag
   `censored_days_excluded`.
3. Absence of inventory evidence is not evidence of no stockout. IF at least half
   of the usable days have `no_inventory_evidence`, THEN the series SHALL be
   flagged `stockouts_undetectable` and the Forecast Explorer SHALL state that
   the forecast may understate demand.
4. THE system SHALL NOT infer a stockout from zero sales, sales gaps, or
   snapshots on other days (existing ingestion rule, D-13).
5. Forecasting SHALL NOT model stockouts in the future. Constrained fulfilment
   belongs to simulation.

## Requirement 6: Cold start

### Acceptance criteria

1. THE system SHALL NOT produce a forecast when the calendar span of known history
   is below 14 days (`cold_start`) or the usable days are below 14
   (`insufficient_history` or `censored_history`), per R21. A new product and newly
   imported data cannot be told apart and SHALL both be `cold_start`.
2. WITH 14 to 27 usable days, only `historical_mean`, `tsb_empirical`, and (from
   21 days, with enough residual pairs) `naive` MAY be eligible, and any forecast
   SHALL be flagged `short_history`.
3. THE system SHALL NOT borrow history from other products, stores, or tenants
   in v1 (no category or hierarchy data exists; open decision D-F11).
4. THE system SHALL NOT generate a forecast from supplier terms, names, or any
   heuristic substitute.

## Requirement 7: Series classification and intermittent demand

### Acceptance criteria

1. FOR each series THE system SHALL compute on usable days: `n_usable`,
   `n_positive`, ADI = `n_usable / n_positive`, and CV² of the positive
   quantities.
2. THE system SHALL classify with Syntetos–Boylan cut-offs ADI 1.32 and
   CV² 0.49 into `smooth`, `erratic`, `intermittent`, `lumpy`. Where
   `n_positive = 0` the class SHALL be `no_demand_observed`. The cut-offs are
   literature defaults, unvalidated on Nigerian grocery data (D-F4), and SHALL
   be configuration.
3. THE class SHALL be stored with the forecast and used for eligibility and for
   stratified evaluation.
4. A `no_demand_observed` series (every usable day is zero) SHALL be
   `not_produced` with reason `no_demand_observed`. An all-zero history gives an
   empirical forecast of exactly zero with no uncertainty, which would hide what is
   unknown. The data summary SHALL still be stored and shown. WITH one or two
   positive usable days only `historical_mean` MAY be eligible; with none of the
   models eligible the reason is `insufficient_demand_events`.
5. `possibly_discontinued` SHALL be flagged when the last positive usable sale is
   older than `max(28, 4 x median inter-demand interval)` days. It changes no
   model behaviour.

---

## Requirement 8: Model interface, eligibility, selection, fallback

### Acceptance criteria

1. EVERY model SHALL implement one interface (design §4.2): given a
   `TrainingSeries`, a `ModelConfig`, a horizon, and a `RandomSource`, it
   returns a `ForecastResult` (per-day predictive distributions) or a typed
   `ModelFailure`. Models SHALL NOT raise for valid inputs (I-F13).
2. Eligibility SHALL be decided before fitting from the data profile and the
   unit, using the matrix in design §4.3. A model SHALL NOT run when ineligible
   (I-F11).
3. Policy `rule_v1` SHALL select the primary model by rule, not by performance:
   `negbin` for discrete products of class `smooth` or `erratic` when eligible;
   otherwise `tsb_empirical` when eligible (this covers continuous units and
   `intermittent` or `lumpy` series); otherwise `historical_mean`. No
   performance-based selection exists until backtest evidence is accepted (R16.4).
4. THE baseline role SHALL be `seasonal_naive` when eligible, otherwise
   `historical_mean`. A baseline SHALL be generated for every produced series.
5. A fallback SHALL be an explicit, ordered, recorded chain. Every attempted
   model and its ineligibility or failure reason SHALL be stored. A forecast
   SHALL never silently differ from the requested model (I-F11).
6. IF the data gates pass and no model is structurally eligible, THEN the outcome
   SHALL be `not_produced` with reason `model_ineligible`; IF an eligible model was tried
   and every one failed, THEN `model_failure`. Each model's reason or failure code SHALL
   be stored in `reason_detail`.
7. THE policy name and version SHALL be stored. Changing a rule or a default
   SHALL change the config hash.

## Requirement 9: Predictive distribution contract

### Acceptance criteria

1. EVERY stored forecast SHALL include the full quantile grid `q9-v1`:
   levels 0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99, for every target
   date (I-F5). The grid is a superset of the minimum set in domain-model.md.
2. Quantiles SHALL be nondecreasing in level (I-F2), `>= 0` (I-F3), finite, and
   integers for discrete products (I-F9). The database SHALL enforce these with
   CHECK constraints in addition to domain validation.
3. For discrete support the quantile SHALL be `Q(p) = min{k : F(k) >= p}`. For
   an empirical distribution it SHALL be the inverse empirical CDF (no
   interpolation), so quantiles are observed values.
4. THE median SHALL be `Q(0.5)`. THE mean SHALL be the distribution mean. Both
   are derived from the distribution and stored only with it (I-F5).
5. Tail levels (0.01, 0.99) that a model extrapolates beyond its data SHALL be
   flagged `tail_levels_extrapolated`. THE rule: a level `p` is supported by data
   only if `n_eff >= 1 / min(p, 1 - p)`.
6. Where a parametric family is used, THE system SHALL store its type and
   parameters per target date (`distribution_spec`) so the CDF and a seeded
   sample can be recomputed.

## Requirement 10: Aggregation across horizons

### Acceptance criteria

1. THE system SHALL support cumulative-window distributions for
   `[t+1 .. t+k]`, `k = 1..H`.
2. Window quantiles SHALL NOT be computed as sums of daily quantiles. Window
   means SHALL equal the sum of daily means (I-F10).
3. WINDOW distributions SHALL be built from **cumulative samples** of the model's
   stated joint predictive: `N = 10,000` paths, shared uncertain parameters across the
   days that share them, conditionally independent days, running sums along the same
   path (design §5.4). Window quantiles SHALL be quantiles of those cumulative samples.
   Closed-form variances are test oracles only. Each window row SHALL state
   `window_method`, `mc_paths`, and flag `window_mc`.
4. Baselines SHALL NOT have window distributions in v1 (no joint distribution is
   defined). The API SHALL state `window_unavailable`. Consumers SHALL NOT construct
   one from daily quantiles.
5. Sampling SHALL be by inverse-transform sampling from the model quantile
   function using counter-based streams addressed by `(key path, index)` (R11).
6. THE dependence structure SHALL be stated per model and stored with the model
   parameters. Serial correlation, cross-product dependence, and
   occurrence-size dependence are not modelled and SHALL be listed as limitations.
   Cross-SKU dependence is not provided; per-SKU streams are independent by
   construction, which is an assumption, not a finding.
7. Window quantiles SHALL be nondecreasing in `k`, and a window SHALL NOT change
   when the requested horizon `H` grows (I-F19).
5. Sampling SHALL be by inverse-transform sampling from the model quantile
   function using the injected `RandomSource` (R11).

## Requirement 11: Determinism, randomness, numerical safety

### Acceptance criteria

1. THE same series, config, code version, platform fingerprint, and seed SHALL
   give byte-identical stored output (I-F4, I-F12).
2. Each series SHALL use its own random stream derived from
   `(run_seed, store_id, product_id, role)` so a series' result does not depend
   on other series or on processing order (I-F12).
3. Code SHALL NOT read the clock or use global random state inside `domain/`.
4. Outputs SHALL be finite. Inputs outside the numeric range
   (`mean > 1e9`, `n_usable = 0`, all weights zero) SHALL produce
   `ModelFailure` with a stable code, never NaN, infinity, or an exception
   (I-F13).
5. Reproducibility metadata SHALL be stored with each run: code version (git
   SHA), dependency lock hash, config hash, input snapshot hashes, `as_of`,
   seed, and a platform fingerprint (Python, numpy, scipy versions, CPU
   architecture). Missing values SHALL be recorded as `unknown` and flagged, not
   omitted (I-F14).
6. Cross-platform replay SHALL be compared at stored precision with a documented
   tolerance, not bitwise (I-F12).

## Requirement 12: Forecast generation and limits

### Acceptance criteria

1. WHEN an analyst or admin submits `POST /api/v1/forecast-runs` with a store,
   1..100 products, an origin, a horizon, optional `as_of`, optional `policy`,
   optional `seed`, and a `client_request_id`, THE system SHALL read the inputs
   under the store's shared lock at one `K`, generate in memory, and write the
   run in one transaction.
2. A repeated `client_request_id` for the same tenant SHALL return the original
   run (200), never a second run, so a retry after a failed connection is safe.
3. Run status SHALL be `completed` (every series produced),
   `completed_with_failures` (some `not_produced`), or no run at all on
   infrastructure failure (atomic: nothing partial is stored).
4. Every requested series SHALL appear in the run as `produced` or
   `not_produced` with a reason. A series is never silently absent.
5. Limits (products per run, horizon, window) SHALL be set from measurements
   (task 24), as ingestion limits were. Until then the defaults are 100 products,
   `H = 28`, `W = 366`.
6. Runs SHALL be advisory data: no module reads a forecast to place an order
   (I-L2).

## Requirement 13: Persistence and provenance

### Acceptance criteria

1. Forecast rows SHALL be immutable. The application role SHALL have INSERT and
   SELECT only on every `forecasting` table and no UPDATE or DELETE (I-F6).
2. A series record SHALL contain: forecast id, run id, tenant, store, product,
   role, outcome and reason, origin, horizon, requested model, model used and
   version, model parameters, fallback chain, series class, data summary,
   quality flags, input hash, input batch ids, config hash, seed used, and an
   output hash.
3. THE input hash SHALL be SHA-256 of a canonical encoding of the usable/masked
   series (date, status, exact quantity text, censoring flag), base unit, and
   origin. A replay that re-reads the same `K` SHALL reproduce it (I-F14).
4. Input batch ids SHALL include batches that contribute through coverage
   claims. This needs an ingestion read extension (task 1).
5. Evaluation SHALL write only to `evaluation` tables and SHALL never update a
   forecast (I-F6, I-E5). Scores reference a forecast by id and output hash.
6. A replay endpoint SHALL recompute a run from stored provenance and report
   `match`, `match_within_tolerance`, or `mismatch` with the differing
   field, without writing.

## Requirement 14: Backtesting and evidence classes

### Acceptance criteria

1. EVERY evaluation SHALL carry an `evidence_class`:
   `A_statistical_rolling_origin`, `B_knowledge_time_replay`, or `C_prospective`
   (I-E11). The class SHALL appear in the stored record, the API, and every UI
   screen showing a metric.
2. **Class A.** One read at `K_eval`; for origin `t_k` the training series SHALL be
   built from data with `business_date <= t_k`, the later dates removed from the series
   object, not hidden by a flag. Targets `t_k+1 .. t_k+H` are all later than every
   training date. Origins are strictly increasing (I-E1, I-E5). Class A SHALL be
   labelled optimistic: coverage claims and rows recorded later make training data
   more complete than it was at the time (limitation L-E1, ADR 0008).
3. **Class B.** For each origin the training data SHALL be read at
   `K_k = end of local day t_k + origin_lag`, and actuals at a later
   `actuals_as_of`. An origin whose `known_fraction` is below `min_known_fraction`
   SHALL be excluded and counted `knowledge_time_unreconstructable`. IF no origin
   qualifies the request SHALL fail with 422 `knowledge_time_unreconstructable`. A
   class B request SHALL NEVER be answered with class A results.
4. **Class C.** Stored forecasts scored later (R17). The only class free of the
   knowledge-time limitation.
5. THE claims matrix of design §6.1 SHALL govern wording. In particular, no class A
   result SHALL be presented as expected production error, and no class SHALL be
   used for claims about cold-start products, promotions, holidays, or business
   impact.
6. A leakage test SHALL perturb every observation after `t_k` and require
   bitwise-equal forecasts (I-F1, I-E5).
7. A target day SHALL be placed in exactly one stratum: `uncensored_confirmed`,
   `uncensored_unverified`, `censored`, or `missing` (I-E10). `missing` days are counted
   and excluded; `censored` days are reported separately and never in the headline
   (I-E3, I-E4).
8. Every model SHALL be scored on the identical set of (series, origin, target) as the
   baseline (I-E9). Series for which a model is ineligible at an origin are counted per
   model, not dropped silently.

## Requirement 15: Metrics

### Acceptance criteria

1. THE system SHALL compute per target the following, with the exact definitions
   in design §6.2: absolute error of the median (for MAE), signed error of the
   mean (for bias), pinball loss at each grid level, and interval hit
   indicators.
2. Aggregates SHALL be: MAE, WAPE, MASE, bias (absolute and relative), mean
   pinball loss and weighted quantile loss per level, central interval coverage
   for nominal 50, 80, 90, 98 percent, and a reliability table (nominal level
   vs empirical hit rate with a Wilson 95 percent interval and `n`).
3. WAPE SHALL be `sum|y - median| / sum y` pooled over the group. IF `sum y = 0`
   THEN WAPE SHALL be `null` with reason `zero_actuals`, never 0, infinity, or
   NaN (I-E6). The same holds for relative bias.
4. MASE SHALL scale by the in-sample mean absolute difference at lag 7 over
   usable pairs of the training window, SHALL be `null` when that scale is zero or
   fewer than 14 pairs exist, and SHALL be reported only for classes `smooth` and
   `erratic` (I-E6).
5. Aggregates across series SHALL be ratios of sums, not means of ratios
   (I-E7). Where a per-series mean of ratios is reported, it SHALL be labelled.
6. Pinball loss SHALL be `>= 0`, and 0 only for a perfect forecast (I-E2).
7. A group with fewer than `min_scored_points` (default 200) targets SHALL show
   counts only, no metric (avoids unreliable numbers).
8. Because supports are discrete, coverage for `each` products is expected to be
   at least nominal. The report SHALL state this and SHALL NOT call
   over-coverage a defect without comparing to the model-implied hit rate.

## Requirement 16: Baseline comparison and sparse series

### Acceptance criteria

1. THE comparison metric SHALL be the pooled ratio
   `skill = 1 - sum(pinball_model) / sum(pinball_baseline)` over identical targets,
   plus the geometric mean of per-series loss ratios (so high-volume SKUs do not
   dominate), each with a seeded block-bootstrap interval over origins within
   series and then over series.
2. Results SHALL be stratified by series class, by baseline model used, by
   horizon bucket (1-3, 4-7, 8-14, 15-28), and by `uncensored_confirmed` vs
   `uncensored_unverified`.
3. Sparse series (`intermittent`, `lumpy`) SHALL be scored with
   pinball, coverage and bias only. MASE SHALL NOT be reported for them, and
   WAPE SHALL be reported only pooled.
4. A model SHALL be called "better than the baseline" only if a pre-registered rule
   (design §6.5) holds on an identified dataset. THE rule's thresholds are
   policy parameters recorded in the backtest config (D-F13).
5. Policy changes (`rule_v1` to a later version) SHALL cite the backtest id that
   supports them.

## Requirement 17: Scoring stored forecasts

### Acceptance criteria

1. WHEN actuals become available for a stored forecast's target dates, THE
   system SHALL be able to score it at a chosen `scored_as_of` and append rows to
   `evaluation` without touching `forecasting`.
2. Rescoring at a later `scored_as_of` SHALL append new rows. Earlier scores are
   never changed.
3. Live scores SHALL be reported separately from backtest scores. Only live scores
   on forecasts generated before the actuals existed count as forward evidence.

## Requirement 18: Security, tenancy, roles, demonstration data

### Acceptance criteria

1. Every forecasting and evaluation table SHALL have `tenant_id`, RLS on
   `app.tenant_id`, and tenant-scoped repository methods. A test SHALL verify
   cross-tenant reads return nothing.
2. Reads SHALL need `viewer` or above. Creating runs, backtests, and scores SHALL
   need `analyst` or `admin`. Service accounts MAY run forecasts. They cannot
   approve anything (I-L1 unchanged).
3. Forecasts for a demonstration tenant SHALL carry the tenant's `data_origin` in
   responses and be labelled in the UI. Any metric computed on synthetic data
   SHALL be labelled synthetic wherever shown.
4. Logs SHALL contain ids, counts, and hashes, never quantities by series.
5. THE module SHALL make no outbound network calls.

## Requirement 19: Forecast Explorer contract

### Acceptance criteria

See design §10. The contract SHALL provide historical actuals with status,
median, 50/80/90/98 percent bands, SKU and horizon selection, model and policy
identification, data-quality context, flags and limitations, baseline comparison,
and the track record. It SHALL NOT provide a composite confidence score.

## Requirement 20: Evidence and claims

### Acceptance criteria

1. Documentation and UI SHALL NOT state accuracy, calibration, or business impact
   unless tied to a stored backtest or live-score id on identified data.
2. Statistical tests on synthetic data SHALL assert model recovery of the known
   generating process within justified tolerances. They SHALL NOT be quoted as
   real-world accuracy.
3. Every default threshold in this spec is an initial value without evidence
   and SHALL be marked `params_default_unvalidated` on every forecast until a
   backtest id is attached to the policy version.

## Requirement 21: Outcome taxonomy and completeness

### Acceptance criteria

1. EVERY requested (store, product) SHALL receive exactly one primary result with
   `outcome` `produced` or `not_produced`. A produced primary SHALL have a baseline
   result. No requested product SHALL be missing from a run, and no extra product SHALL
   appear (I-F18). Duplicate requests are rejected before work; unknown products
   reject the whole request with 404.
2. A `not_produced` result SHALL have exactly one `reason_code` from: `unsupported_input`,
   `cold_start`, `stale_history`, `censored_history`, `insufficient_history`,
   `no_demand_observed`, `model_ineligible`, `model_failure`, chosen by the gate
   ladder of design §3.4 (first match wins), and SHALL store every gate condition that
   held in `contributing_conditions` and per-model detail in `reason_detail` (I-F21).
3. ONLY `produced` results SHALL have point or window rows. The database SHALL reject
   rows for a `not_produced` series.
4. A `produced` result SHALL list quality flags, each with a severity `info`, `caution`,
   or `degraded`, and a boolean `degraded`. `params_default_unvalidated` is always
   present until a backtest id is attached to the policy.
5. THE API and UI SHALL show, for each outcome, the reason in plain language and the
   data summary. A `not_produced` result SHALL never render as a blank chart, a zero
   line, or a missing row.
6. A downstream consumer (simulation, optimization, recommendation) SHALL treat every
   `not_produced` product as **unknown demand**: no substitution of zero, a last value,
   or a default; no omission of the product from its own output; the reason is carried
   into its explanation. A consumer MAY use a `degraded` forecast only with every
   degraded flag shown.
7. `no_demand_observed` SHALL NOT be presented as zero demand.

## Requirement 22: First vertical slice (forecast preview)

### Acceptance criteria

1. THE system SHALL provide `POST /api/v1/forecast-previews` (viewer or above):
   read-only computation for 1..20 products of one store, returning an outcome for
   every requested product, the primary forecast with predictive distributions, a
   baseline comparison with evidence class A, explorer data, and provenance. Nothing
   SHALL be written. `persisted` SHALL be `false` (I-F22).
2. Provenance SHALL include `as_of`, origin, per-series `input_sha256` (calendar-complete,
   with states), `input_batch_ids`, config hash, policy and model versions, seed, code
   version, lock hash, platform fingerprint (`unknown` when unavailable, flagged), and
   a `content_sha256` that repeats for a repeated request with the same `as_of`.
3. THE slice SHALL use baselines only (`slice_v0`), add no numerical dependency, and
   run against labelled synthetic data and against data imported through the existing
   import flow.
4. THE Forecast Explorer v0 SHALL display history with each day state (observed,
   observed zero, missing as a gap, censored, pre-exposure), median and 50/80/90/98
   percent bands, the baseline comparison with its evidence-class label and optimism
   notice, flags with plain text, not-produced reasons, and provenance. No bare point
   forecast and no confidence score.
5. Tenant isolation, demonstration labelling, missing-versus-zero semantics, censoring
   exclusion, seeded streams, and leakage tests SHALL all hold in the slice.
6. THE slice SHALL carry `params_default_unvalidated` and SHALL make no accuracy claim.

---

## Open decisions (not assumed)

| ID | Question | v1 behaviour |
|---|---|---|
| D-F1 | Window length (182), `negbin` half-life (28 days), TSB `alpha` (0.05), `beta` (0.1) and priors, `N = 10,000` paths | Placeholders; tuned only through a pre-registered backtest grid with a time split. A sensitivity report is required (design §4.4.5) |
| D-F2 | Default `pre_exposure_policy` (`mask` vs `keep`) | `mask`. Biases slow movers upward; `keep` biases new SKUs downward; compared in class A backtests before any change |
| D-F3 | `negbin`: Beta–NB posterior with tempering to `n_eff` and plug-in dispersion, or Plan B plug-in NB | Beta–NB if verification V1 to V8 passes, else Plan B (design §4.4.4) |
| D-F4 | Intermittency cut-offs 1.32 / 0.49 | Literature defaults, unvalidated here |
| D-F5 | Censoring: exclusion vs censored likelihood; what a 21:00 zero snapshot implies for the day | Exclude the whole day |
| D-F6 | Synchronous generation vs background jobs | Synchronous, limits measured (task 24) |
| D-F7 | Ingestion allows 10,000 rows per file, so 180 days of 2,000 products is about 36 files | Product question; limits history depth in practice |
| D-F8 | Retention or partitioning of forecast rows (about 28 rows x 2 roles per series per run) | None in v1 |
| D-F9 | Backtest optimism on backfilled history (L-E1) | Disclosed; forward live scoring is the corrective |
| D-F10 | Exogenous drivers and yearly or festive seasonality | Not modelled; history is too short and no data exists |
| D-F11 | Cross-product pooling | Not in v1 |
| D-F12 | Source of git SHA and lock hash at deploy | Build-time environment variables; `unknown` plus flag in dev |
| D-F13 | Thresholds of the "beats baseline" rule | Set at the evidence gate (task 25) |
| D-F14 | Scheduled or timer-triggered runs | Manual only; a timer may run forecasts later (they approve nothing) |
| D-F15 | Pack conversion of forecasts | Out of scope; optimization converts base quantity to packs |
| D-F16 | Returns | Rejected at ingestion; forecasts target gross sales demand |
| D-F17 | Add an optional catalog attribute for the date a product was listed or ranged (`listed_from`) | Not present and not invented. Needs approval and a data source; exposure inference stays until then |
| D-F18 | Class B parameters: `origin_lag`, `min_known_fraction`, `actuals` maturity lag | Placeholders (06:00 next day, 0.8, 7 days) |
| D-F19 | Optional declared "as known from" time on uploads, to make class B possible for backfilled history | Not built. Declared, unverifiable metadata; needs approval |
| D-F20 | Who may run previews (viewer vs analyst) and the preview limits | Viewer and above, 20 products, 8 comparison origins |
| D-F21 | May downstream modules use `degraded` forecasts? | Only with the flags shown; the rule belongs to the recommendation spec |
| D-F22 | Whether `not_produced` products trigger a "needs manual decision" work item | Out of scope; this spec only requires the reason be carried |
