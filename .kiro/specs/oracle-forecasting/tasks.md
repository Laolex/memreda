# Tasks: ORACLE Probabilistic Forecasting

Specification only. No task here is started. Revision 2 restructured the plan: a
usable, stateless **forecast preview** now comes first, and persistence, extra
models, and heavier evaluation follow. Every task ends with `make verify`;
integration tasks also need `make db-up`; UI tasks add `make frontend-e2e`.
Invariant markers use `@pytest.mark.invariant("I-…")`. Task 9 narrows
`NOT_YET_IMPLEMENTED` in `test_invariant_coverage.py` as invariants get tests, so
the meta-test guards the new IDs too.

Principle: move the first working forecast forward, not the rigor back. The slice
keeps tenant isolation, missing-versus-zero, calendar preservation, censoring
exclusion, seeded streams, provenance, leakage tests, fault injection, explicit
eligibility and failure, and no confidence score. It defers only what a working
forecast does not need: tables, scipy, extra models, class B, and live scoring.

## Implementation status

Updated as tasks complete. Findings that changed the specification are listed under the task.

- [x] **Task 1** (coverage batch id). `DailySalesEntry.coverage_batch_id` (additive), exposed by
  `GET /daily-sales`; `docs/data-contracts.md` updated. Unit and integration tests, including
  retraction visible as of an earlier knowledge time (I-D11).
- [x] **Task 2** (streams, canonical hashing, run metadata). No third-party dependency.
  *Finding:* with 53 bits, the top uniform `(2^53 - 1 + 0.5) / 2^53` rounds to exactly 1.0 in
  float64, breaking "strictly inside (0, 1)". The stream now uses 52 bits (design 8.3 updated).
  The test that found it is kept. Seeds are 63-bit so they fit PostgreSQL `bigint`.
- [x] **Task 3** (calendar-indexed series, exposure, gates, taxonomy). Modules
  `forecasting/domain/{flags,config,series,gates,hashing}.py`. 50 unit tests and 13 property tests.
  The input-hash golden value was derived independently (plain `hashlib` and `json`) and then
  compared with the implementation. Mutation check: six re-introduced faults (axis compression,
  missing as zero, censored quantity kept, weekday by position, ADI off by one, exposure-day
  boundary) are each caught; one survivor exposed a missing boundary test, now added.
  *Findings that changed the spec:* G3 is an explicit counterfactual and G4 is reported only when
  `span >= 14` (design 3.4); `unclassified` series class; contract defects (gaps, duplicates,
  wrong end date, inconsistent day records) raise `SeriesContractError`, while data-contract
  violations (negative, over-limit, fractional for a discrete unit) are returned as G0
  `unsupported_input`, never raised.
- [x] **Task 4** (distributions, baselines, eligibility, `slice_v0`). Modules `quantiles`,
  `distributions` (`Empirical`), `eligibility` (matrix as data), `models/{base,residual,seasonal_naive,
  historical_mean,naive,registry}`, `policy`, and the public `forecasting/api.py`. No new dependency.
  *Decisions and findings:*
  - Distributions use integer counts and exact fractions, so a quantile is the smallest observed value
    whose CDF reaches the level, with no tolerance (the earlier 1e-12 epsilon is unnecessary).
  - The import contract "forecasting never imports ingestion or catalog" (ADR 0006) was added now,
    not in task 9. Two existing boundary tests used `forecasting -> ingestion.api` as their example of
    an allowed import; they now use `simulation`, and new tests prove the contract by injection.
  - `historical_mean` also requires enough usable days inside its 56-day sample, which is stricter
    than the whole-series minimum in the original matrix.
  - `slice_v0` baseline role is `historical_mean` else `naive`, never the primary's model (design 4.3).
  - A series that fails a data gate (including G0, where no series exists) goes through
    `reject_series`; no model is asked anything.
  - Mutation check: twelve re-introduced faults across models, policy and distributions are each
    caught. The first run let one survive: residual pairs computed by position instead of calendar
    date passed every test because the brute-force comparison used a gap-free series. Unit and
    property tests now compare against an independent calendar definition on gappy series.
- [x] **Task 5** (class A evaluation, pure). Modules `evaluation/domain/{evidence,strata,metrics,
  bootstrap,compare,rolling,report}.py` and `evaluation/api.py`. No new dependency.
  *Decisions and findings:*
  - Per-target losses and every ratio of sums are exact `Fraction`s, so a model compared with
    itself has skill exactly 0 and no tolerance can hide a defect. Only the Wilson interval and
    the bootstrap use floats (bootstrap in a fixed order, one counter-based stream per resample).
  - Each fold's training series is built from a date-sliced prefix of the history, with
    exposure evidence taken from that same prefix. Leakage tests rewrite everything after an
    origin (hand-written and Hypothesis-generated) and require bitwise-equal fold forecasts.
  - A model that is ineligible, fails, or sits behind a failed data gate at an origin is counted by
    reason in `RollingResult.unavailable`; it is never scored as zero (I-E9).
  - Two models are compared only on targets both produced. If they disagree on the actual or the
    stratum of the same target, that is a defect and raises.
  - The evaluation module has its own import contract: no `ingestion`, no `catalog`.
  - The bootstrap first used prefix sums over resampled blocks; it now draws explicit origin
    indices (`draw_origin_indices`) so the resampling itself is testable.
  - **Consequence for task 6:** the default minimum of 200 targets per group (R15.7) withholds
    small groups. A preview of a few products and origins will show pooled numbers but withhold
    most slices (per class, per horizon bucket). The UI must show "withheld, N of 200 needed",
    never a number computed from too little data.
  - Mutation check: sixteen re-introduced faults (future exposure evidence, a prefix one day too
    long, wrong pinball sign, WAPE as a mean of ratios, zero-denominator as zero, censored
    targets in the comparison, a shared bootstrap stream, and others) are each caught.
- [x] **Task 6** (preview service and endpoint). `application/forecasting.py`
  (`ForecastingService.preview`), `web/forecasting.py` (`POST /api/v1/forecast-previews`),
  `ForecastingPorts`, wiring in `app.py`, output/config/content hashes in
  `forecasting/domain/hashing.py`, reason texts (`REASON_TEXT`). Regenerated frontend types.
  *Decisions and findings:*
  - One read at one knowledge time `K` under the store's shared lock, then pure computation. The
    leakage test commits a late sales file, a late coverage claim and a retraction after `K` and
    requires the response at `K` to be byte-identical, and shows the later `K` does see them.
  - A viewer may preview (it writes nothing; D-F20). Row counts in 12 tables are unchanged after
    previews.
  - `content_sha256` covers the request (store, origin, horizon, `as_of`, seed, config hash) and,
    per product in request order, outcome, reason, input hash and output hashes. The comparison
    has its own `comparison_sha256` and is not part of the content hash, so a persisted run
    without a comparison can carry the same value (I-F22).
  - Two response models named `StoreOut` / `ProductOut` collided in OpenAPI, which silently
    renamed the catalog schemas and broke the frontend type aliases. Renamed to
    `PreviewStoreOut` / `PreviewProductOut`; a unit test now fails on any module-prefixed schema.
  - **Performance, measured on an Intel m5-6Y57 laptop (4 threads), synthetic 182-day series:**
    the first version took 46 s for 20 products with a 4-origin comparison. Profiling showed time
    in repeated `Fraction` arithmetic, per-draw stream calls and per-sample residual lists. Fixes,
    each tested against the plain definition it replaced (`test_forecast_fast_paths.py`):
    cached quantile grid and exact mean in `Empirical` (bisect, integer mean); per-target losses
    computed once in integer millionths; residuals counted once per lag per series (view memo);
    one block of uniforms per bootstrap resample. A preview computes a bootstrap interval for the
    **pooled** comparison only; other slices keep their exact point skill and carry
    `interval_not_computed`. Batch reports (`build_class_a_report` default) still bootstrap every
    slice.
  - Measured after the fixes (seconds): 1 product 0.2 / 0.5 / 0.8 / 1.3; 5 products 0.4 / 2.5 /
    4.2 / 6.5; 20 products 1.8 / 9.9 / 20.8 / 36.1, for no comparison / 4 origins / 8 origins /
    8 origins x 14 days at horizon 28. Limit set from these: **products x comparison origins
    <= 80** (`preview_comparison_too_large`), plus 20 products, 8 origins, spacing <= 28 days and
    window plus comparison <= 366 days. These are measurements of one slow machine, not a
    service-level promise.
  - Mutation check: ten faults in the service (wrong knowledge time, coverage claims unnamed,
    origin rule dropped, results reordered, seed missing from the hash, stock evidence ignored,
    missing turned into zero, wrong not-found entity, window ignored, comparison of one product)
    are each caught by the integration tests.
- [x] **Task 7** (synthetic forecasting dataset). The demo seed adds store `DEMO-LAGOS-02` with
  180 days for 12 SKUs, each one known process (`FORECAST_SKUS` in `seed.py`); 3 more seeded
  batches (`EXPECTED_BATCHES` 5 to 8). An integration test requires every SKU to reach its
  intended outcome (8 produced; `no_demand_observed`, `stale_history`, `cold_start`,
  `censored_history`) and checks the states each was built to show (gaps, a 10-day stockout,
  120 pre-exposure days, fractional kg, intermittent class). Breaking the stale or censored SKU
  in the generator makes that test fail. The workspace store and its tests are unchanged.
  *Consequence:* an existing demo tenant seeded with 5 batches counts as incomplete, so the next
  `seed-demo` creates a new demonstration tenant id; the old one stays, labelled.
- [x] **Task 8** (Forecast Explorer v0). `pages/Forecast.tsx`, `components/ForecastChart.tsx`
  (SVG, no new dependency), `lib/forecast.ts` (pure: default origin, limits, chart geometry, a
  defensive comparison reader). Route `/forecast` and a navigation entry.
  *Decisions and findings:*
  - Masked days are never drawn as values: the history line breaks and each masked day has its
    own mark (`?` missing, `⚠` zero stock, `·` pre-exposure). A zero from a coverage claim is
    drawn differently from a zero row. Forecasts are four nested bands plus the median; the
    baseline median is an optional dashed overlay.
  - Every forecast value is labelled estimated; the result says "Not stored". No multi-day
    totals (the baselines define no joint distribution) and no composite confidence score.
    A product that is not forecast says "Unknown demand: no forecast is made" with the reason
    text, and its card hides the "model settings are defaults" caution (no model ran).
  - The comparison panel names evidence class A, prints the L-E1 notice, shows withheld groups
    as "Withheld: N of 200", and says how to get a number when everything is withheld.
  - Screenshot review led to: 8 weeks of history by default (selectable 4 / 8 / 17), the mean
    shown to two decimals with the exact value as a tooltip, the forecast legend hidden when
    nothing is forecast, and the origin label kept inside the chart.
  - **Demo data ages.** The seed ends on the day it runs, while the origin defaults to the
    store-local yesterday. The page now shows "Latest data for this store: D … Use the latest
    data date" (from the data-quality read), and the e2e test uses it, so it does not depend on
    when the seed ran. The default stays yesterday: for a live retailer stale data must show.
  - Tests: 100 Vitest tests (pure logic, page behaviour on typed synthetic fixtures). Playwright
    against the real backend: the demo store (every SKU's outcome on screen) and a live tenant
    (CSV uploaded through the import screen, committed, forecast; the three skipped days are
    missing marks and the window's earlier days are counted as missing, not zero). The forecast
    e2e test has its own live tenant: sharing one broke the workspace test's "no profile yet"
    step, because test files run in any order.
- [x] **Task 9** (slice hardening).
  - Import contracts for forecasting and evaluation landed with tasks 4 and 5.
  - `tests/unit/test_domain_purity.py`: an AST check that `forecasting/domain` and
    `evaluation/domain` read no clock, global randomness, environment or files; it is shown to
    catch 15 kinds of impurity and to allow pure code.
  - `tests/property/test_fault_injection.py`: 14 faults applied to a copy of `src/` (never the
    working tree), each run against named detector tests in a subprocess, plus a control run of
    the unmodified copy. A fault counts as caught only on a test failure, not an import error.
    *Finding:* "fractional quantities rounded to whole units" survived, because every residual
    test used whole numbers; `test_residual_models_keep_fractional_quantities_exactly` was added.
  - `test_invariant_coverage.py` now requires every I-F and I-E invariant except six listed
    with the task that will test them (I-F6, I-F10, I-F15, I-F17, I-F19, I-E8), and fails if a
    deferral goes stale. New markers: I-F5, I-F16, and a direct I-F12 test (a product's
    forecast is identical alone, first, or last in a request).
  - **Checkpoint (human), still open:** run the slice on a real-format CSV from a retailer.
    None exists in the repository.

- [x] **Task 10** (exposure from all history). Ingestion read
  `exposure_evidence(store, products, up_to, as_of)` returns `ExposureFacts` (first positive
  sale, first positive stock count) over all committed history, active-batch aware.
  `all_history_exposure` ignores evidence dated after the origin (I-F1). Previews use basis
  `all_history`; `window_only` remains the fallback inside pure evaluation when no evidence
  is passed. Tests: `tests/integration/test_forecast_exposure.py` (a sale before the window,
  retraction before and after `K`, positive versus zero stock counts, a first sale after the
  origin). *Consequence:* the seed SKU `DEMO-FC-NEWSKU` has an earlier sale, so it is no
  longer flagged `exposure_window_only` or degraded; the seed test and e2e were updated.
- [x] **Task 11** (metrics, calibration, power controls). `CalibrationRow` gives each central
  interval a Wilson verdict (`consistent`, `under_covering`, `over_covering`); only
  under-coverage is flagged as a defect (over-coverage is expected for whole units).
  `model_metric_slices` reports by series class and horizon bucket; intermittent and lumpy
  classes have WAPE null (`sparse_class_reported_pooled_only`).
  `tests/property/test_evaluation_power.py`: a too-narrow forecaster is flagged; a model
  against itself has skill 0; an oracle has skill above 0 with an interval excluding 0
  (at least 18 of 20 seeds); on noise, significance on 40 seeds fails at 7 or more (binomial
  tail 0.34% at the nominal 5%, 71% at 20%); a probe of 200 noise datasets measured 3.5%.
  I-E8 (true quantiles minimise expected pinball) is tested exactly and by Monte Carlo and is
  no longer deferred.
- [x] **Task 12** (backtests). `application/backtests.py`, `web/backtests.py`,
  `POST /api/v1/backtests` and `POST /api/v1/backtests/exposure-policy-comparison`
  (`docs/api-v1.md`). Nothing stored. Shared reader `application/forecast_inputs.py` (also
  used by the preview). `ClassAReport` became `BacktestReport` (alias kept).
  - Class B: training as known at 06:00 store time the morning after the origin, actuals as
    known 7 days after the day after the last target, `min_known_fraction` 0.8 (D-F18). All
    three are request parameters and placeholders until real upload timing is seen.
  - Tests: `tests/integration/test_backtests.py` (class A labelled optimistic; class B on
    history loaded at once refused with `knowledge_time_unreconstructable`; a fixed `as_of`
    ignores late batches, a late claim and a retraction, and missing target days are counted,
    not scored; policy comparison; roles; limits; tenant isolation) and
    `tests/integration/test_backtests_replay.py` (weekly uploads with one week held back:
    per-origin knowledge times and known fractions, exclusion counting, immature actuals
    refused with `no_scorable_origin`, replay at a fixed `as_of`). Three faults added to the
    fault-injection suite (class B answered as class A; class B training or actuals read
    with current knowledge); all are caught.
  - *Finding (replay):* with one week uploaded late, class B refused the next origin through
    the `stale_history` gate and counted that origin's targets as missing actuals, where
    class A scored both. That gap is the optimism L-E1 warns about.
  - *Finding (D-F2, synthetic only):* on three products whose first sale was 16 days before
    the earliest of 8 origins, with claimed zeros before it, `mask` left `naive` and
    `seasonal_naive` unavailable at the three earliest origins (too few residual pairs for
    their intervals), while `keep` scored them; the comparison uses only targets both
    scored. This is a coverage difference, not evidence about accuracy. D-F2 stays open
    until identified data exists.
  - *Measured limit:* 50 products x 8 origins (400 folds) took 41 s (class A), 53 s (class B)
    and 81 s (comparison) on a development machine with synthetic data, so
    `MAX_BACKTEST_FOLDS` is 160. Task 24 revisits this with background jobs.
  - Backtests need `analyst` or `admin` (previews allow any role) because of their cost.
- [x] **Task 13** (numerical dependencies and families). numpy and scipy added (ADR 0007
  addendum, task 13), with `scipy-stubs` for `mypy --strict`. `core/random_np.py`:
  `uniform_array`, equal to the scalar stream bit for bit (Hypothesis, including indices
  near 2**63). `forecasting/domain/families.py`: `BetaNegativeBinomial`, `GammaPoissonNB`
  (also the Plan B plug-in NB via `from_mean_dispersion`) and `ZeroInflatedEmpirical`, all
  with `quantile`, `cdf`, `mean_exact`, `quantiles` and `spec`; `distribution_from_spec`
  now reads every family. Typed refusals: `heavy_tail` (`a <= 2`), `invalid_parameter`,
  `numeric_range`, `numeric_error`, never NaN.
  - Tests: `tests/unit/test_forecast_families.py` (V1 to V4, refusals, table extension),
    `tests/property/test_forecast_family_properties.py` (CDF definition for every family,
    ordered, nonnegative, whole-unit grid quantiles, spec round trip, totality),
    `tests/unit/test_random_np.py`. Two faults added to the fault-injection suite (a count
    quantile one step too high; a vector mixer that differs); both caught.
  - *Findings:* scipy's `nbinom.pmf` returns NaN at `p = 0` and `p = 1`, so V1's reference
    integrand defines the endpoint limits itself. QAWS quadrature loses precision for
    large Beta exponents, so V1 uses it only for `b < 1` and plain adaptive quadrature
    otherwise. The families are not yet used by any model (tasks 14 and 15).
- [x] **Task 14** (`negbin` and the derivation gate). `forecasting/domain/models/negbin.py`
  (design 4.4.4): calendar-time weights, weekday groups when each weekday has at least 8 usable
  days, moment dispersion with the leverage factor, Jeffreys level posterior, Beta-NB
  predictive, Gamma-Poisson limit below `phi = 1e-6`, `heavy_tail_posterior` when `a <= 3`,
  `degenerate_level`, Plan B behind `negbin_variant`. New `ModelConfig` fields and an
  eligibility row (discrete only, 28 usable, 10 positive, primary only). Registered, but no
  policy uses it yet: `slice_v0` is unchanged and `rule_v1` needs `tsb_empirical` (task 15).
  `DayForecast` now holds any family.
  - **Gate: passed, the posterior ships** (ADR 0007 addendum, task 14). V5 SBC p-values
    0.97 / 0.06 / 0.76; V6 all 18 cells within 4 standard errors (worst +3.4); Plan B
    under-covers the 95% level (z down to -5.3). Report:
    `docs/reports/negbin-verification-synthetic.md` (`make report-negbin`, about 15 minutes).
  - Tests: `tests/unit/test_forecast_negbin.py` (parameters by hand, weekday groups, Gamma-
    Poisson limit, heavy tail, degenerate level, Plan B, eligibility, calendar weights),
    `tests/property/test_forecast_negbin_properties.py` (dense versus sparse, translation,
    censored invariance, totality on awkward inputs), `tests/property/test_negbin_verification.py`
    (V5 with a negative control, V6 on three cells, Plan B and level-shift negative controls, V7).
    Four faults added (position weights, no leverage factor, weakened heavy-tail guard,
    posterior forgetting `r`); all caught.
  - *Finding (V7):* the dispersion estimate is biased low at high dispersion (14-22% at
    `phi = 1.5`) and often clamps to 0 at low volume (38-43% at mean 0.7, `phi = 0.1`).
  - *Finding (open):* a weekday group with no sales at all is `degenerate_level` and fails
    the whole model (14% of 56-day fits at mean 0.7, `phi = 1.5`). A store closed one day a
    week with claimed zeros would never get `negbin`. Options (fall back to one group, or
    treat a group of claimed zeros as zero demand that day) need a design decision; none is
    implemented.
  - *Finding (harness test):* Hypothesis reached subnormal losses (5e-324) in the bootstrap
    fast-path test, where `log(model / baseline)` underflows. Real losses are 0 or at least
    about 1e-9, so the domain is now stated on `SeriesLossPath` and the generator draws
    from it; production code is unchanged.
- [x] **Task 15** (`tsb_empirical` and sensitivity report).
  `forecasting/domain/models/tsb_empirical.py` (design 4.4.5): calendar-discounted
  Beta-Bernoulli occurrence (no initial state), sizes weighted per sale event over the latest
  50, daily predictive `ZeroInflatedEmpirical`. All arithmetic is exact: the size weights
  `(1 - beta)^rank` are scaled to integer counts, so results do not depend on the platform.
  Eligibility row (any unit, 14 usable, 3 positive, primary only); flags `few_demand_events`
  (under 10 positive days), `size_support_limited`, `weekday_effect_not_modelled`. Registered;
  no policy uses it yet.
  - Tests: `tests/unit/test_forecast_tsb.py` (parameters by hand, moments and quantiles
    against the exact pmf, calendar weights with a gap, `p_tilde` equal to the TSB recursion
    within `0.95^366`, the prior's pull on rare items, eligibility, whole units and observed
    kilogram sizes, the 50-size limit), `tests/property/test_forecast_tsb_properties.py`
    (dense versus sparse, translation, sizes unchanged by inserted gaps, censored invariance,
    totality). Two faults added (position weights, size ranks reversed); both caught.
  - Sensitivity report `docs/reports/tsb-sensitivity-synthetic.md` (`make report-tsb`, six
    synthetic fixtures, alpha x beta x prior). *Findings:* for a rare item (7 sales in 182 days)
    the settings move `p_tilde` from 0.006 to 0.143 and the 99% quantile from 0 to 12, so the
    prior and `alpha` are first-order choices there (D-F1). For a rate that rose from 0.1 to 0.5
    over the last 30 days, `p_tilde` is 0.24 to 0.37: the model lags a change, more so with a
    small `alpha`. For frequent sales the settings barely matter.
  - *Open:* the production policy `rule_v1` (design 4.3) is not implemented. Both new models
    are available but previews and backtests still use `slice_v0`; wiring `rule_v1` (with its
    series-class condition) needs a task, and should follow the task 17 checkpoint.
- [x] **Task 16** (cumulative windows). `forecasting/domain/windows.py`
  (`WindowDistribution`, type-1 quantiles of path sums, the tail-count rule, a per-path CDF
  table sampler, a checked library quantile); `negbin_draws` / `negbin_windows` and
  `tsb_draws` / `tsb_windows` (design 5.4, 4.4.5). `N = 10,000` paths; streams
  `("win", "level", g)`, `("win", "day", h)`, `("win", "size", i)`, `("win", "size_boost", i)`.
  `validate_result` checks windows (one per `k`, mean equal to the sum of daily means,
  nondecreasing in `k`, dependence stated). Flag `window_mc`. Baselines keep no windows and
  the preview reports `windows_unavailable_reason: no_joint_distribution`; the preview
  response now carries `windows` (empty for baselines). `ModelConfig.windows` turns them off;
  the evaluation harness does so. Output hash `fcast-output-v2` when windows exist.
  - Tests: `tests/unit/test_forecast_windows.py` (the Bernoulli counterexample; one-day
    window equal to the daily marginal within 4 Monte Carlo standard errors; analytic means;
    nondecreasing in `k` and unchanged when `H` grows; seeds change windows and never daily
    marginals; `negbin` and `tsb_empirical` moment oracles within 4 standard errors, with a
    check that the `negbin` test tells shared from independent days; size uncertainty raises
    the variance and keeps the mean; baselines and the off switch; kilogram sums). I-F10,
    I-F17 and I-F19 are no longer deferred. Three faults added (one uniform reused for every
    day, for each model; a day stream keyed by the horizon); all caught.
  - *Measured* (development machine, synthetic series, one product): `negbin` with one group
    83 ms at `H = 14`, 123 ms at 28; with seven weekday groups 0.5-0.65 s; at about 600 units a
    day (library path) 0.85 s and 1.5 s; `tsb_empirical` with 3 sizes about 0.1 s, with 37
    sizes about 0.75 s. Fine for single forecasts; a 20-product preview with these models
    could take 10-30 s, which task 24 must address before `rule_v1` is wired in.
  - *Finding:* scipy's `gammaincinv` cost varies about 4x with the uniforms drawn (35 ms to
    140 ms per 10,000); a Newton inverse built on `gammainc` was slower, so it was not used.
- [x] **Task 17** (synthetic benchmark; **checkpoint closed: revise `rule_v1`**).
  `tests/fixtures/synthetic/benchmark.py` generates ten regimes, each with its true daily
  distribution (smooth, erratic, intermittent, lumpy, level shift, censored, gappy, new SKU,
  serially correlated, closed Sundays), runs all five models side by side through the class A
  harness, and scores each against the true distribution ("loss / oracle", I-E8), with
  coverage and Wilson verdicts, skill against `historical_mean` on common targets (block
  bootstrap), reasons for folds not scored, and time per fit. `make report-benchmark` writes
  `docs/reports/oracle-benchmark-synthetic.md` and `.json` (seed 17, 40 series per regime,
  dataset SHA-256 per regime; `ARGS="--export DIR"` writes the datasets as labelled CSV) and
  fails if a recovery check fails. `tests/property/test_benchmark_recovery.py` runs the checks
  on five regimes at 6 series. The production policy is still `slice_v0`.
  - Recovery checks (claims, not accuracy figures): no model beats the true distribution;
    `negbin` does not under-cover where correctly specified; censored and missing targets are
    reported apart; the level-shift negative control under-covers; the heavy-tail guard
    refuses most lumpy folds. All pass.
  - *Findings (synthetic only; the NB-generated regimes favour `negbin` by construction):*
    - `negbin` is closest to the oracle in 8 of 10 regimes, with skill over `historical_mean`
      above 0 (interval excludes 0) on smooth, censored, gappy, level shift, new SKU and
      serially correlated (+0.12, the regime outside every model's assumptions). On erratic
      the interval contains 0. It is calibrated (over-covering, as expected for whole units)
      wherever the process is stationary.
    - `negbin` is refused on 95% of lumpy folds (`heavy_tail_posterior`), 100% of
      closed-Sunday folds (`degenerate_level`), 13% of new-SKU folds.
    - `tsb_empirical` is never better than `historical_mean` on intermittent or lumpy series
      (interval contains 0), is worse on the smooth-type regimes, and its 98% interval (and
      on serially correlated also its 90%) under-covers in 8 regimes: a single day cannot
      exceed the largest size seen (`size_support_limited`). It beats `historical_mean` only
      after the level shift.
    - `seasonal_naive`, the `rule_v1` baseline, is worse than `historical_mean` in most regimes.
    - Median time per daily fit (windows off): `negbin` about 8 ms, `tsb_empirical` about 4 ms,
      baselines under 2 ms.
  - **Checkpoint (human), closed:** revise `rule_v1` (design 4.3, ADR 0007 addendum "task
    17"): `negbin` for smooth discrete products only, else `historical_mean`; baseline
    `historical_mean`, or `naive` when it is the primary; `tsb_empirical` and `seasonal_naive`
    comparators only; no closure inferred; previews without windows until task 24.
    Activation is task 20a, after persistence; `slice_v0` stays in production until then.
- [x] **Task 18** (migration 0006 and repository). `migrations/versions/0006_forecasting.py`
  creates schema `forecasting` with `forecast_run`, `forecast_series`, `forecast_point` and
  `forecast_window`: RLS on `app.tenant_id`, INSERT and SELECT only for the app role, the
  append-only trigger (also binding the table owner), default privileges like the other
  modules. Rules are declarative where possible:
  - `forecasting.chain_is_valid` (a CHECK) enforces the chain semantics of design 4.5: known
    statuses, each candidate once, at most one `selected` and only when produced, the
    selected entry is the series' model, `not_tried` only after it, and the requested model
    is in the chain;
  - the run's `config.policy` must name the run's `policy_id` and `policy_version`, and
    `status` must agree with the counts;
  - points and windows reference their series through composite foreign keys onto
    `outcome = 'produced'` and a generated `has_windows` column, so no row can exist for a
    not-produced series (I-F21) or a windowless one; `horizon_step = target_date - origin_date`
    and the whole-unit rule use columns carried by those keys;
  - completeness (I-F18) is a deferred constraint trigger on runs and series, checked at
    commit: one primary per requested product, one baseline per produced primary and no
    other, one point per horizon day, one window per day when windows exist. A committed
    run cannot gain a series later.
  `forecast_series.position` keeps request order. `forecasting/domain/records.py` holds the
  policy-agnostic records with the same checks in Python; `AttemptStatus` gains
  `not_applicable` and `not_tried` with documented meanings, and `validate_chain` checks a
  chain (optionally against the policy's full candidate list).
  `forecasting/persistence/{tables,repository}.py`: `SqlForecastRunRepository` (insert,
  get by id, find by client request id; `RunAlreadyExists` on a duplicate request).
  - Tests: `tests/integration/test_forecast_schema.py` (34): a run of the test-only policy
    `test_tsb_first`, which selects `tsb_empirical` where `rule_v1` would not, read back
    identically, chain and policy included; a `not_applicable` entry kept apart from
    ineligibility; duplicate request refused; UPDATE, DELETE, TRUNCATE refused for the app role
    on all four tables and for the table owner by the trigger; quantile order, negative values,
    non-integer values for a discrete product, negative means and wrong horizon steps refused
    by the database; six malformed chains refused; a policy mismatch and a wrong status
    refused; no points or windows for a not-produced series, no windows for a windowless one;
    fewer than 10,000 paths refused; `value_kind` fixed to `estimated`; incomplete runs
    refused at commit with nothing left behind; cross-tenant reads empty at the RLS level and
    cross-tenant writes refused. `tests/unit/test_forecast_records.py` (11) covers the Python
    side; the migration and privilege tests now include `forecasting`. I-F6 and I-F15 are no
    longer deferred. Three faults added (series order, JSON null for missing params, a chain
    check that ignores the selected model); all caught.
  - *Not in this task:* creating runs from the pipeline (task 19) and replay (task 20). The
    full test-only-policy scenario, persisted from a run and replayed, is a task 20 test.
  - **Review hardening (migration 0007).** A CHECK passes when its expression is NULL and a
    PL/pgSQL `IF` with a NULL condition skips its branch, so in 0006 a chain entry without
    `status` (for a not-produced series) and a run whose `config` had no `policy` were
    accepted. 0007 makes every test NULL-safe, requires string reasons, forbids JSON-null
    `model_params`, requires the policy definition to carry ordered `primary_candidates` and
    `baseline_candidates` lists, and checks at commit that each chain lists exactly those
    candidates **in order**. `validate_chain` compares in order (it compared sorted lists),
    and `RunRecord.validate` checks every chain against its run's policy; the repository calls
    it before writing. 30 raw-SQL cases added; with 0007 removed, 21 of them fail (the holes),
    9 pass (cases 0006 already refused). One fault added (set comparison instead of order),
    caught; a duplicated fault entry from task 18 removed.
- [x] **Task 19** (persisted runs). `ForecastingService.create_run` (`RunRequest`,
  `RunOutcome`) runs the preview pipeline (`_compute`, shared with `preview`), maps the result
  to a `RunRecord` and stores it in one transaction. Idempotency and hashes are specified in
  design 7.2a: `request_sha256` (`fcast-request-v1`) for request identity, `run_sha256`
  (`fcast-run-v1`) for integrity, `content_sha256` for preview equivalence, all over canon-v1
  values (`core/canonical.py`: floats refused, NFC strings, UTC microsecond timestamps, exact
  decimals). Migration 0008 stores the two new hashes, lets a series refused at gate G0 omit
  input hash, summary, exposure and class (together, and only then), and revises the chain
  rules. Writes need `analyst` or `admin`; the request must name the service's policy.
  - **Chain semantics revised (design 4.5).** Every candidate of a role is now recorded in
    policy order: after the selected model the rest are `not_tried` (eligible) or
    `ineligible` (with reasons), never fitted; `not_evaluated` marks every candidate when a
    data gate refused the series, and holds exactly when the reason is a gate reason. The
    runner used to stop at the selected model, and gate refusals had an empty chain; under
    0007's ordered-chain rule such runs could not have been stored. Previews show the same
    longer chains.
  - Tests: `tests/integration/test_forecast_runs.py` (9): a run stored whole, read back equal,
    its run hash recomputed, its config the hashed document, its content hash equal to the
    preview's (I-F22), the unsold product a gate refusal with `not_evaluated`; same key and
    body returns the stored run with every model call failing the test; same key with another
    seed, horizon, product order or `as_of` is 409 and stores nothing; same key in another
    tenant is independent; two concurrent identical submissions store one run and both get
    it; concurrent submissions with different bodies keep the winner and refuse the other with
    409 (repeated five times, stable); a retry after the data changed returns the original run
    while a new key sees the change; a failure after every row was written leaves no row and
    the key reusable; viewers refused, unknown policy refused. `tests/unit/test_canonical_v1.py`
    (13) specifies canon-v1 and pins both formats with golden values;
    `test_forecast_schema.py` adds G0 storage and the gate/ineligibility/unbuilt rules;
    `test_migrations.py` adds a 0008 -> 0007 -> 0008 round trip with stored data. Three
    faults added (no fingerprint comparison on a reused key; recomputing on a retry; the race
    loser returning the winner unchecked); all caught.
  - *Findings:* (1) the data summary held rounded floats; stored records now use
    `summary(exact=True)` (6-decimal text), previews are unchanged. (2) 0008's first downgrade
    could not run once a G0 series was stored and dropped the stored hashes; it now keeps
    both and restores 0007's required columns as `NOT VALID` checks. (3) A race loser whose
    lock wait times out is handled like a unique violation.
  - *Open:* the HTTP endpoint for runs and replay are task 20; `rule_v1` is not active.
## Delivery grouping

| Delivery task | Spec tasks | Ends with | What exists afterwards |
|---|---|---|---|
| **06 Vertical slice: forecast preview** | 1-9 | Checkpoint on a real-format CSV | A user selects store and SKUs, sees history, forecast bands, a baseline comparison, flags, reasons, and provenance, on synthetic and on imported data. Nothing stored |
| **07 Evaluation rigor and exposure** | 10-12 | Policy comparison report | Full metrics, class A and B backtests, exposure from all history |
| 08 Probabilistic models | 13-17 | Synthetic benchmark and a go/no-go on `negbin` | `negbin`, `tsb_empirical`, cumulative windows, scipy |
| 09 Persistence and provenance | 18-20 | Persisted, replayable runs | Immutable forecast tables, idempotency, replay, API |
| 10 Evaluation persistence and calibration | 21-23 | Stored backtests, live scoring | Class A, B, C evidence stored; calibration reports; Explorer v1 |
| 11 Performance and limits | 24 | Measured limits | Caps, background-job decision |
| 12 Evidence gate and close-out | 25-26 | Policy decision | Blocked on identified data |

## Milestone 1: vertical slice (delivery 06)

- [x] 1. Ingestion read extension: coverage batch id
  - Add `coverage_batch_id: UUID | None` to `DailySalesEntry` for `observed_zero`
    entries that come from a coverage claim (additive). Expose it in
    `GET /daily-sales` and the generated types. Update `data-contracts.md`.
  - **Tests:** unit test of `fold_daily_sales` (coverage zero carries the id, explicit
    zero row does not, sales day has `batch_ids`); integration test through the API,
    including a retracted coverage batch absent at a later `as_of` and present at an
    earlier one (I-D11).
  - **Verify:** `make test-unit K="daily_sales" && make test-integration K="daily_sales"`
  - _Requirements: R13.4, R22.2_ · Depends on: none

- [x] 2. Core kernel: streams, canonical hashing, run metadata
  - `core/random.py`: counter-based `RandomSource` (scalar, plain Python integers),
    `uniforms(start, n)`, `spawn(*key)`. `core/canonical.py`: canonical JSON and
    `sha256_hex`. `core/runmeta.py`: code version (`MEMREDA_GIT_SHA`), lock hash
    (`MEMREDA_LOCK_SHA256`), both `unknown` when unset, and a platform fingerprint.
    **No new third-party dependency.**
  - **Tests:** golden vectors for a fixed seed and for one `spawn`; uniforms inside the
    open interval over 10^6 draws; a draw does not depend on other draws (random
    access equals sequential); `spawn` stable and distinct per key; canonical JSON
    goldens; `unknown` values are flagged, not omitted.
  - **Verify:** `make verify`
  - _Requirements: R11.1, R11.2, R11.5_ · Depends on: none

- [x] 3. Calendar-indexed series, exposure, gates, outcome taxonomy
  - `forecasting/domain/series.py`: `DayState`, `DayInput`, `SeriesView`,
    `TrainingSeries`, `build_series`, exposure rule with `exposure_basis` (`window_only`
    in this milestone, flagged `exposure_window_only`), profile and classification,
    gate ladder G0-G5, `contributing_conditions`, flag catalogue with severities,
    `config.py`.
  - **Tests:** state precedence; gate ladder, one case per gate and per overlap;
    class boundaries at ADI 1.32 and CV² 0.49; **representation equivalence, calendar
    translation invariance, alignment, lag semantics, masked-value irrelevance, and the
    axis-compression negative control** (I-F7); a series with a date after the origin
    cannot be built (I-F1); exposure cases (I-F20); `Product.created_at` is never an
    input.
  - **Verify:** `make test-unit K="series or gate or exposure" && make test-property K="series"`
  - _Requirements: R2-R5, R7, R21_ · Depends on: 2

- [x] 4. Distributions, baseline models, slice policy
  - `quantiles.py` (grid `q9-v1`, weighted type-1 quantile, quantization,
    `validate_result`), `distributions.py` (`WeightedEmpirical`, `ResidualEmpirical`),
    `models/` (`historical_mean`, `seasonal_naive`, `naive`), `eligibility.py` (matrix
    as data, reason codes), `policy.py` (`slice_v0`, fallback chain),
    `forecasting/api.py`.
  - **Tests:** hand-computed small cases; discrete outputs integers (I-F9); ordered,
    nonnegative, finite (I-F2, I-F3, I-F13); anchor fallback by calendar date; masked
    anchor never replaced by another weekday; table-driven eligibility, one row per
    matrix cell and reason code; chain records every attempt and `fallback_used` iff
    used differs from requested (I-F11); a spy proves an ineligible model never runs;
    censored-day invariance (I-F8); never raises on generated series.
  - **Verify:** `make test-unit K="baseline or naive or mean or eligib or policy" && make test-property`
  - _Requirements: R6, R8, R9, R11_ · Depends on: 3

- [x] 5. Quick evaluation (pure): class A for one request
  - `evaluation/domain/metrics.py` (absolute error, signed error, pinball per level,
    interval hits, WAPE and relative bias with `zero_actuals`, MASE rules),
    `strata.py`, `bootstrap.py` (seeded block bootstrap), `compare.py` (skill, geometric
    ratio), `rolling.py` (class A rolling origins on one read). Output states the
    evidence class and the optimism notice.
  - **Tests:** hand-computed values; `null` with reason for zero denominators (I-E6);
    ratio-of-sums (I-E7); strata partition every target (I-E10); pinball properties
    (I-E2); fold ordering and train-before-evaluate (I-E1); perturb everything after
    `t_k`, folds unchanged (I-E5); identical target sets for compared models (I-E9);
    missing actuals excluded and counted (I-E3); censored reported separately (I-E4);
    a model compared with itself gives skill exactly 0.
  - **Verify:** `make test-unit K="metric or strata or rolling or bootstrap" && make test-property K="metric or rolling"`
  - _Requirements: R14.1-R14.2, R14.6-R14.8, R15, R16_ · Depends on: 4

- [x] 6. Preview service and endpoint
  - `application/forecasting.py` (`preview`), `web/forecasting.py`
    (`POST /forecast-previews`), per design §8.4a: one `daily_sales` read at a fixed
    `K`, calendar-complete `DayInput`, generation per series with failure isolation,
    completeness, comparison block (class A), provenance, `content_sha256`. Generated
    OpenAPI types regenerated.
  - **Tests (integration):** completeness for a request mixing every outcome (I-F18);
    leakage at the database layer: a late batch, a coverage claim, and a retraction
    recorded after `K` leave the result bitwise unchanged (I-F1, I-D11); missing versus
    zero versus coverage; seeded stockouts excluded and counted; cross-tenant request
    returns 404; demonstration tenant label present; repeated request gives identical
    `content_sha256` (I-F4, I-F22); no table is written (row counts before and after).
  - **Verify:** `make test-integration K="forecast_preview"`
  - _Requirements: R2, R12.4, R13 (provenance only), R18, R21, R22_ · Depends on: 1, 5

- [x] 7. Synthetic forecasting dataset (labelled)
  - Extend the seeder (`seed-demo`) with a labelled synthetic dataset of about 180
    days, 12 SKUs, known processes: smooth weekly pattern, erratic, intermittent,
    lumpy, a gappy series, a stockout run with zero-on-hand snapshots, a new SKU
    (first sale inside the window), a no-demand SKU, a continuous-unit SKU, and a
    series whose last days are missing. Every file and batch labelled synthetic. Stays
    within 10,000 rows per file.
  - **Tests:** the seeded tenant is `demonstration`; each SKU reaches the intended
    outcome through the preview (a table of SKU to expected `reason_code` or
    `produced`); the seeder stays idempotent.
  - **Verify:** `make test-integration K="seed_demo"`
  - _Requirements: R18.3, R20, R22.3_ · Depends on: 6

- [x] 8. Forecast Explorer v0 (UI)
  - Page inside the existing app: store and SKU selection (existing product search),
    history chart with state rendering (observed, observed zero, **missing as a gap**,
    censored marker, pre-exposure), median and 50/80/90/98 percent bands, baseline
    overlay and comparison panel with evidence-class label and optimism notice, flags
    with text and severity, not-produced reasons with the data summary, provenance
    panel and the "not stored" label, origin banner and demo badges.
  - **Tests:** Vitest display rules (design §10.3): every number has an interval and an
    `estimated` label, missing renders as a gap, not-produced renders its reason, no
    composite score, evidence class always visible. Playwright against the real backend:
    (a) synthetic tenant, all outcomes; (b) a live tenant: upload a CSV through the
    existing import flow, commit, open the Explorer on it.
  - **Verify:** `make verify && make frontend-e2e`
  - _Requirements: R19, R22.4_ · Depends on: 6, 7

- [x] 9. Slice hardening
  - Import-linter contracts (forecasting and evaluation do not import ingestion or
    catalog). AST purity test for `forecasting/domain` and `evaluation/domain`.
    Fault-injection suite for the faults the slice can express: leak one future day,
    missing as zero, include censored days, **axis compression**, weekday shift after a
    gap, pre-exposure zeros kept while claiming to mask, unsorted quantiles, integer
    rounding, drop the baseline, mean of ratios for WAPE, silently omit a not-produced
    product. Narrow `NOT_YET_IMPLEMENTED`.
  - **Verify:** `make verify`
  - _Requirements: R11, R20_ · Depends on: 8
  - **Checkpoint (human):** run the slice on a real-format CSV from a retailer if one
    exists, review the screens, and decide whether defaults, wording, or thresholds
    need to change before milestone 2.

## Milestone 2: evaluation rigor and exposure (delivery 07)

- [x] 10. Exposure evidence from all history
  - Additive ingestion read `exposure_evidence(store, products, origin, as_of)`:
    first positive sale date, first positive snapshot date, last positive sale date,
    store data start, all as of `K` and active-batch aware. Wire into `build_series`
    (`exposure_basis = all_history`). `pre_exposure_policy` `mask` and `keep`.
  - **Tests:** as-of correctness (retraction before and after `K`, I-D11); a sale before
    the window means no masking; first sale inside the window masks only covered zeros
    before it; no evidence reaches `no_demand_observed`; basis flag switches.
  - **Verify:** `make test-integration K="exposure"` and `make test-unit K="exposure"`
  - _Requirements: R3.5_ · Depends on: 9

- [x] 11. Complete metrics and harness power controls
  - Wilson intervals, reliability table, weighted quantile loss, interval coverage,
    horizon buckets, class strata, minimum-points rule, full comparison with block
    bootstrap, sparse-class handling.
  - **Tests:** known-value Wilson; coverage in [0, 1]; minimum-points rule hides small
    groups; power controls: a too-narrow forecaster is flagged under-covering; a model
    against itself gives skill exactly 0; an oracle gives skill above 0 with an interval
    excluding 0; on noise two models show significant skill no more often than the stated
    rate (fixed seeds, tolerance justified); true quantiles minimize expected pinball
    (I-E8).
  - **Verify:** `make test-unit K="metric or calibration or power" && make test-property K="metric"`
  - _Requirements: R15, R16_ · Depends on: 5

- [x] 12. Backtests: class A full protocol, class B, policy comparison
  - Application service for a backtest (no persistence yet): class A over a store and
    products, class B with reconstructability (`known_fraction`, refusal, exclusion
    counts), `pre_exposure_policy` `mask` versus `keep` comparison, and a report
    labelled with its class and optimism.
  - **Tests (integration):** class B refuses backfilled history
    (`knowledge_time_unreconstructable`) and is never answered with class A (I-E11);
    class B works on progressively imported synthetic history; three-layer leakage test;
    the policy comparison runs on the synthetic dataset.
  - **Verify:** `make test-integration K="backtest"`
  - _Requirements: R14_ · Depends on: 10, 11

## Milestone 3: probabilistic models (delivery 08)

- [x] 13. Numerical dependencies and distribution families
  - Add `numpy` and `scipy` (and a stubs package if `mypy --strict` needs it); ADR 0007
    addendum with reasons. Vectorized stream (`uint64`) equal to the scalar form.
    `BetaNegativeBinomial`, `GammaPoissonNB`, `ZeroInflatedEmpirical`, all with
    `quantile`, `cdf`, `mean`, `spec`.
  - **Tests:** verification V1 to V4 of design §11.6; vector stream equals scalar stream
    exactly; CDF-definition properties (`F(Q(u)) >= u`, `F(Q(u) - 1) < u`) for every
    family.
  - **Verify:** `make verify`
  - _Requirements: R9, R11_ · Depends on: 9

- [x] 14. `negbin` and the derivation gate
  - Implement design §4.4.4 and Plan B. Run V5 to V8 (simulation-based calibration,
    frequentist coverage under the stated process, level-shift negative control,
    estimator study report).
  - **Decision gate:** ship the Beta–NB model only if V5 and V6 pass within the stated
    tolerances; otherwise ship Plan B and record why in the ADR. No unproved term is
    added to rescue the model.
  - **Tests:** hand-computed parameters on tiny series; `heavy_tail_posterior` failure
    and fallback; low-volume, highly overdispersed, constant, single-positive inputs
    return valid output or typed failures, never NaN (I-F13); censored invariance;
    representation equivalence and translation invariance (I-F7).
  - **Verify:** `make test-unit K="negbin" && make test-property K="negbin"`
  - _Requirements: R8, R9, R11_ · Depends on: 13

- [x] 15. `tsb_empirical` and sensitivity report
  - Implement design §4.4.5. Produce the sensitivity report over `alpha`, `beta`, and
    prior on fixtures.
  - **Tests:** daily marginal equals the mixture formula; moments equal pmf sums;
    occurrence weights follow calendar distance (inserting masked days changes
    `S1 + S0` as specified); sizes invariant to masked days; `p_tilde` matches the TSB
    recursion when there are no gaps and the prior is negligible; fewer than 3 positives
    is ineligible; integer quantiles for discrete products.
  - **Verify:** `make test-unit K="tsb" && make test-property K="tsb"`
  - _Requirements: R7, R8, R9_ · Depends on: 13

- [x] 16. Cumulative windows
  - Shared-parameter Monte Carlo, `N = 10,000`, keyed streams, running sums on common
    paths, tail-count rule, `window_mc` flag.
  - **Tests:** window quantiles are never sums of daily quantiles (the Bernoulli
    counterexample, I-F10); `k = 1` equals the daily marginal within Monte Carlo
    tolerance; window mean is the analytic sum; `negbin` and `tsb_empirical` oracles
    for mean and variance (design §5.4); window quantiles nondecreasing in `k` and
    prefix-stable in `H` (I-F19); same seed same windows, different seed changes windows
    and not daily marginals (I-F12); a fault that reuses one uniform for every day is
    caught; baseline windows report `window_unavailable`.
  - **Verify:** `make test-unit K="window" && make test-property K="window"`
  - _Requirements: R10_ · Depends on: 14, 15

- [x] 17. Synthetic benchmark and checkpoint
  - Reproducible script that runs all five models over generated processes (smooth,
    erratic, intermittent, lumpy, level shift, censored, gappy, new SKU) through the
    class A harness and writes a report labelled synthetic with generator seeds. It
    shows implementation correctness and where models break, not real performance.
  - **Verify:** the script's recovery assertions plus `make verify`. Then human review:
    keep `rule_v1`, change defaults, or stop.
  - _Requirements: R16, R20_ · Depends on: 12, 16

## Milestone 4: persistence and provenance (delivery 09)

- [x] 18. Migration 0006 and repository
  - Tables of design §7.1 including outcome and reason columns, exposure, `degraded`,
    RLS, INSERT and SELECT only, mutation-rejecting triggers, CHECK constraints, the
    not-produced-has-no-points trigger, and the run completeness constraint.
  - **Tests (integration):** upgrade and downgrade on an empty database; app role cannot
    UPDATE or DELETE; non-monotone, negative, non-integer-for-discrete rows rejected;
    rows for a `not_produced` series rejected (I-F21); a run with a missing primary
    result rejected (I-F18); cross-tenant read returns nothing; `value_kind` constraint
    (I-F6, I-F15).
  - **Verify:** `make db-up && make test-integration K="forecast_schema"`
  - _Requirements: R13, R18, R21_ · Depends on: 9

- [x] 19. Persisted runs
  - `create_run`: same pipeline as the preview, then one write transaction;
    `client_request_id` idempotency including a concurrent double submit; atomicity;
    preview equivalence.
  - **Tests (integration):** the persisted run's `content_sha256` equals the preview's
    for the same request (I-F22); same id returns the same run; concurrent submit
    creates one run; injected failure leaves no rows; concurrent ingestion commit during
    a run; order and composition independence of a series' output (I-F12); stored bytes
    deterministic across two runs.
  - **Verify:** `make test-integration K="forecast_run"`
  - _Requirements: R12, R13_ · Depends on: 16, 18

- [ ] 18-20 requirement (task 17 checkpoint): persistence is policy-agnostic. Stored runs keep
  policy id, version and canonical definition; `fallback_chain` with every candidate of the
  policy and its status (`selected`, `ineligible`, `failed`, `skipped`, `not_applicable`,
  `not_tried`) and reasons; the data-gate, `model_ineligible` and `model_failure` reasons kept
  apart; model config and provenance; `windows_unavailable_reason`. A test stores and replays a
  run under a second, test-only policy to show nothing depends on `slice_v0`.
- [x] 20. Replay and HTTP API for runs
  - `verify` use case with tolerance classes, routers of design §9, OpenAPI, regenerated
    types, `docs/api-v1.md` entries now that they exist.
  - **Tests:** `verify` is `match`, still `match` after unrelated later imports, 
    `match_within_tolerance` under a simulated fingerprint change, `mismatch` when stored
    bytes are altered in a test database by the migrator role; role matrix; error codes;
    no response contains a point forecast without its quantiles.
  - **Verify:** `make verify`
  - _Requirements: R12, R13.6, R18_ · Depends on: 19
  - *Done (2026-12-04).* `compare_runs` (forecasting/domain/replay.py) checks the stored
    record against its own `run_sha256` first, then inputs, outcomes and configuration
    exactly, then output hashes, with the relative `1e-6` tolerance only when the platform
    fingerprint differs. Tests: `tests/unit/test_forecast_replay.py` (each rule, Hypothesis
    on the tolerance) and `tests/integration/test_forecast_verify.py` (match; match after
    later imports; within tolerance under a simulated platform; mismatch after the migrator
    role alters a stored point with the trigger disabled; role matrix; cross-tenant 404s;
    every day of every read has all nine quantiles). `POST /forecast-runs` now answers 201
    for a new run and 200 for a stored one. `GET /forecast-series/{id}/explorer` and the
    scores routes stay with tasks 23 and 22.

- [x] 20a. Activate `rule_v1` (approved at the task 17 checkpoint)
  - Implement the revised policy of design 4.3 (series-class condition, `not_applicable` and
    `not_tried` chain entries, baseline rule, comparators), switch previews, runs and backtests
    to it, and compute no windows in previews (`deferred_performance`).
  - **Tests:** each clause of the rule on a series built for it; a closed-weekday series falls
    back to `historical_mean` with `degenerate_level` recorded; the chain lists every candidate;
    the baseline is never the primary; previews carry no windows and say why; stored runs
    replay with policy `rule_v1`.
  - _Requirements: R8_ · Depends on: 17, 20
  - *Done (2026-12-05).* `RULE_V1` with the named condition `discrete_smooth` on `negbin`; a
    false condition is `not_applicable` (`rule:class_not_smooth`, `rule:unit_not_discrete`) and
    the model is not asked; the requested model is the first one the rule asks, so a
    non-smooth product is not flagged `fallback_used`. The application, previews, runs and
    backtests run `rule_v1`. Stored runs also compute no windows (`deferred_performance`): the
    windows switch is part of the model config, so windows in runs only would break I-F22.
    Verify rebuilds policy and configuration from the stored config document, so `slice_v0`
    runs stay verifiable. Tests: `tests/unit/test_forecast_rule_v1.py` (24),
    `tests/integration/test_forecast_verify.py` (rule_v1 run equals its preview and replays;
    slice_v0 run replays on a rule_v1 server; missing model refused; HTTP).

## Milestone 5: evaluation persistence, scoring, calibration (delivery 10)

- [ ] 21. Migration 0009 and stored backtests
  - Evaluation tables of design §7.5, repositories, backtest endpoints for classes A and
    B, stored metrics, the L-E1 notice and `evidence_class` on every record.
  - **Tests (integration):** stored forecasts byte-identical before and after evaluation
    (I-F6, I-E5); metrics recomputable from stored points; permissions; size cap enforced;
    `evidence_class` constraint (I-E11).
  - **Verify:** `make test-integration K="backtest_store"`
  - _Requirements: R14, R15, R16_ · Depends on: 12, 20

- [ ] 22. Live scoring (class C) and calibration reports
  - Append-only `live_score` rows keyed by `scored_as_of`; reliability tables and
    horizon-bucket calibration; the score maturity lag.
  - **Tests:** import later actuals, score, rescore later, earlier rows unchanged;
    missing and censored handling; no write to `forecasting`.
  - **Verify:** `make test-integration K="live_score"`
  - _Requirements: R17_ · Depends on: 21

- [ ] 23. Explorer v1 and persisted-run read model
  - `GET /forecast-series/{id}/explorer`, runs list, track record panel with evidence
    classes, Explorer reads stored runs as well as previews.
  - **Tests:** payload against seeded data; every flag has text; track record empty state
    reads "No backtest evidence"; Vitest and Playwright updated.
  - **Verify:** `make verify && make frontend-e2e`
  - _Requirements: R19_ · Depends on: 22

## Milestone 6: performance (delivery 11)

- [ ] 24. Measurement and limits
  - `make measure-forecasting` with `MEASURE` lines for: 100 products x `W = 366` x
    `H = 28` end to end, windows at `N = 10,000`, `negbin` quantiles at a mean of 1e5,
    a backtest of 100 series x 26 origins x 3 models, the largest run's write, memory
    high-water mark, a scaling check at `n` and `2n`. Set `MAX_PRODUCTS_PER_RUN`,
    `MAX_HORIZON`, preview limits, and backtest caps from the numbers; decide on
    background jobs.
  - **Verify:** run the target; limits documented with date and machine.
  - _Requirements: R12.5_ · Depends on: 23

## Milestone 7: evidence and close-out (delivery 12)

- [ ] 25. Evidence gate
  - Needs identified data: pilot retailer files or an agreed dataset with a licence
    review (open). Run a pre-registered class A and, if reconstructable, class B
    backtest; store them; attach their ids to the policy version; decide the ETS gate,
    `pre_exposure_policy`, and default changes. Without data this task is **blocked** and
    every forecast keeps `params_default_unvalidated`.
  - _Requirements: R16.4, R20_ · Depends on: 21

- [ ] 26. Close-out
  - Steering and docs updated to what exists, task statuses, ADR addenda, README status,
    `make verify`, `make db-migrate`, `make test`.
  - _Depends on:_ all
