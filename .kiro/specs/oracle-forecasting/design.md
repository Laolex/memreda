# Design: ORACLE Probabilistic Forecasting

References: `requirements.md` (R1-R22), steering files, ADR 0006-0008, invariants
I-F1..I-F22 and I-E1..I-E11. Specification only; no code exists for it.
Revision 2 (refinement pass) is summarized in §0.

## 0. Revision 2: decisions changed in the refinement pass

| # | Earlier decision | Now | Why |
|---|---|---|---|
| 1 | I-F7: masking a day and deleting it give identical output | Calendar-indexed series. Dense-with-mask and sparse dated lists are equivalent; deleting a date and renumbering is a defect with a negative control (§3.2, I-F7) | Deleting a day compresses the axis, moves lags, shifts weekdays, breaks target alignment |
| 2 | TSB as a smoothing recursion with an initial value and a floor, windows with fixed sizes | Calendar-time discounted Beta–Bernoulli occurrence, event-time discounted empirical sizes, Dirichlet size uncertainty in windows (§4.4.5) | A full predictive distribution with exact daily marginals and no initialization parameter |
| 3 | `negbin` with moment-matched level term, shrinkage constants, a single shared level error | Beta–negative-binomial posterior predictive of a Gamma–Poisson hierarchy, per-weekday groups, moment dispersion with leverage correction, heavy-tail guard, Plan B (§4.4.4) | The earlier formulas had no derivation. The shrinkage priors are removed. A mean-shift term the earlier approximation missed is now in the exact result |
| 4 | Closed-form NB windows | All windows from cumulative samples of the stated joint model, `N = 10,000`; closed forms are test oracles only (§5.4) | One mechanism for all models; no hidden moment-matching error |
| 5 | Trim leading days before the first sale inside the window | Exposure evidence over all history; mask only covered zeros before it; no SKU age is inferred (§3.3) | The old rule trimmed real zeros for slow movers and equated a sale date with an introduction date |
| 6 | Ad hoc reasons (`insufficient_coverage`, `no_eligible_model`, ...) | Gate ladder G0 to G5 and M1, M2 with one reason code, all contributing conditions stored, flag severities (§3.4) | Overlaps removed; downstream behaviour defined; completeness invariant |
| 7 | One backtest mode with a caveat | Three evidence classes A, B, C and a claims matrix (§6.1) | Different questions, different valid claims |
| 8 | Persistence, API and evaluation tables before the first usable forecast | A stateless **preview** vertical slice first; persistence in a later milestone (tasks.md) | A working product earlier, with provenance carried by content hashes |
| 9 | numpy and scipy added at the start | Slice adds no dependency; numpy and scipy arrive with the probabilistic models | Baselines need neither |
| 10 | Sequential SplitMix64 | Counter-based, stateless streams addressed by `(key path, index)` (§8.3) | Order independence, vectorization, prefix-stable horizons |
| 11 | `tsb` smoothing `alpha = 0.1` | `alpha = 0.05` | `alpha = 0.1` gives an effective count near 10, too noisy for rare events; still a placeholder (D-F1) |

## 1. Overview and critical review

ORACLE reads daily sales as of a knowledge time, builds a masked training series,
runs eligible models that return per-day predictive distributions, stores them
immutably, and scores them later. Statistical code is pure. The application layer
does I/O and orchestration.

```
 ingestion read model ──► [application: SeriesLoader] ──► TrainingSeries (pure DTO)
                                                              │
        policy + eligibility ──► models (pure, seeded) ◄──────┘
                                      │ ForecastResult
                                      ▼
                    [application] ──► forecasting schema (insert-only)
                                      │ forecast ids + hashes
                    evaluation (pure metrics) ◄── actuals as of K2 ──► evaluation schema
```

### 1.1 Review of the proposed model ladder

| Proposal | Decision | Reason |
|---|---|---|
| Naïve | **Implement** (comparator, not a default) | Cheap. Needs an empirical-residual distribution to be probabilistic (§4.4). Useful as a sanity floor in backtests |
| Seasonal naïve (m = 7) | **Implement as the baseline** | Weekly rhythm is the strongest regularity in daily grocery sales (an assumption to verify). Hard to beat honestly |
| Historical mean | **Implement** (reference and last fallback) | Empirical climatological distribution; eligible with 14 usable days |
| ETS | **Defer, with an entry gate** | See 1.2 |
| Croston, SBA | **Do not ship as models** | Point forecasters of mean demand. A distribution needs an extra assumption that the method does not provide. SBA corrects Croston's bias but neither handles obsolescence. TSB covers the same ground and decays. They may be added later as mean-only references in evaluation |
| TSB | **Implement as `tsb_empirical`** | Discounted Beta–Bernoulli occurrence times a discounted empirical size distribution. A full predictive distribution, not TSB's point recursion (§4.4.5). Named honestly as a probabilistic extension |
| Gamma–Poisson / NB | **Implement as a Beta–negative-binomial posterior predictive with estimated dispersion; fall back to plug-in NB if verification fails** | See 1.3 and §4.4.4 |

### 1.2 Why ETS is deferred

1. Masked days (missing, censored) break the regular grid. State-space handling
   is possible but the standard libraries do not support it cleanly, and imputing a
   masked day violates "never fabricate observations" in spirit.
2. Count support: Gaussian ETS puts mass below zero, and clipping distorts the
   lower quantiles. A count-valued ETS is a research task.
3. Yearly seasonality is unobservable. A read returns at most 366 days, and the
   ingestion limit of 10,000 rows per file makes deep history costly (D-F7).
4. The dependency cost is real (statsmodels pulls pandas, patsy; StatsForecast
   pulls numba) and the architecture steering says the choice "follows an
   evaluation spec". This spec's answer is: neither in v1.
5. No evidence exists that ETS beats seasonal naïve or `negbin` on this data.

**Entry gate:** ETS is added only if a backtest (task 25) on identified data shows
the pre-registered gain (§6.5) over the best shipped model on the series where ETS
is eligible, and an ADR records the dependency decision.

### 1.3 The Gamma–Poisson trap

A Poisson likelihood with a conjugate Gamma prior on the rate gives a Negative
Binomial posterior predictive whose overdispersion comes only from parameter
uncertainty. That shrinks as history grows, so the predictive converges to
Poisson, whose variance equals its mean. Real daily sales are overdispersed
beyond that, so the intervals would be too narrow exactly for the series with the
most history. `negbin` therefore models day-level heterogeneity explicitly
(dispersion `phi`, estimated by a moment estimator) and carries the posterior
uncertainty of the level on top (§4.4.4). The `phi -> 0` limit is the classic
Gamma–Poisson model and is flagged `poisson_gamma_limit`.

### 1.4 Other design choices challenged

| Proposal or default | Decision |
|---|---|
| `forecasting` imports `ingestion.api` to read data | **No.** `forecasting` defines a `TrainingSeries` DTO. The application layer adapts the existing daily-sales read into it (ADR 0006). The module has zero dependency on ingestion or catalog and its pure code is testable without a database |
| Persist Monte Carlo samples | **No.** 100 series x 28 days x 1,000 samples is 2.8 M numbers per run. Store the quantile grid plus the distribution spec; regenerate samples from the seed |
| One table for forecasts and backtests | **No.** Backtest forecasts live in `evaluation` and the `forecasting` schema stays production-only and insert-only |
| A plug-in model registry or feature store | **No.** A static dict of five model classes. Revisit when a sixth exists |
| A job queue | **No.** Synchronous with measured limits (as ingestion). D-F6 |
| A single "confidence" score | **No.** An unvalidated number is fabricated precision. Show flags, counts, and the track record |
| Performance-based automatic model selection | **No** until evidence exists. A rule-based policy is auditable |
| `statsforecast` / `statsmodels` / `pandas` | **No.** numpy and scipy only (ADR 0007) |
| Cross-SKU pooling | **No.** No category exists (D-F11) |

## 2. Verified grounding

Checked in the repository at commit `19d1f9b`.

| Fact | Source | Consequence |
|---|---|---|
| Daily sales read: one entry per (product, date) with `status` in `observed`, `observed_zero`, `missing`; `quantity_base_qty` is null iff missing | `ingestion/domain/daily_sales.py` | Direct input; masking is trivial and exact |
| `observed_zero` comes from an explicit zero row or from an `all_products` coverage claim covering the date | same, `coverage_record.scope = 'all_products'` | A product the store never stocked still gets covered zeros. Leading-zero trimming (D-F2) |
| Censoring flag `possibly_censored` only when an active snapshot that date has zero on hand; `no_stockout_observed`; `no_inventory_evidence` | same | The only stockout evidence. Absence is not proof |
| Demo snapshots are taken at a time of day set by the profile (21:00 in the seed) | `seed.py` | A zero at 21:00 may not censor the morning. D-F5 |
| `as_of` strictly earlier than now; fixed `as_of` gives an immutable answer (I-D11) | `application/common.py`, ADR 0004 | A forecast at (origin, K) is replayable |
| `recorded_at` is the batch commit time, so a history file loaded today has `recorded_at = today` for all of it | `data-contracts.md` | Real-time backtesting is impossible on backfilled history. L-E1 |
| One read: at most 366 days, at most 100 products | `application/ingestion.py` `MAX_QUERY_*` | v1 window and run size limits |
| Synchronous ingestion limit 10,000 rows per file | ADR 0004 | History for large assortments needs many files (D-F7) |
| Entries expose `batch_ids` for sales-derived days, but coverage-derived zeros have `batch_ids = ()` | `DailySalesEntry` | Provenance gap. Task 1 adds the coverage batch id |
| Product has `sku`, `name`, `base_unit` (`each`, `kg`, `g`, `litre`, `ml`). Only `each` is discrete | `catalog/api.py`, `BaseUnit.is_discrete` | Integer support only for `each`. No category, no listing date |
| Store has an IANA `timezone` | `catalog/api.py` | "Completed business day" is evaluated in store time |
| Supplier terms hold `lead_time_days_min/max`, pack size, MOQ, unit cost | catalog | Not used by forecasting. Informs `H` default of 14 only |
| Sales rows may carry revenue and unit price (optional) | `0004` | Not used (no price history, product rule on back-filling) |
| `core` has `Clock`, `FixedClock`, `DECIMAL_CONTEXT`. It has no `RandomSource`, no git SHA, no lockfile hash | `core/` | Task 2 adds them |
| Module schemas `forecasting` and `evaluation` exist from migration 0001, empty | `0001` | Tables go in migrations 0006 (hardened by 0007 and 0008) and 0009 |
| App role gets INSERT only via explicit GRANT; default is SELECT only | `0002` | Insert-only forecast tables need no trigger beyond the missing grant (plus a mutation-rejecting trigger as defence in depth, as for the ledger) |
| Layers: `forecasting` above `ingestion` and `catalog`; `evaluation` above `forecasting`; `application` above all | `.importlinter` | Dependency direction is already enforced |
| numpy, scipy, pandas are **not** installed | `pyproject.toml` | A new dependency decision (ADR 0007) |
| No holiday calendar, promotion, price history, weather, or category data exists | schema | Not features in v1 |
| `Product.created_at` is when the record was created in Memreda | `catalog/api.py` | Not a SKU introduction date; never used as age |
| No listing, ranging, delisting, or planogram data. Supplier-terms `valid_from` is a purchasing validity period | schema | SKU age and availability are unknown. Exposure is inferred only from sales and positive snapshots (§3.3) |
| `observed_extent` is per store. No per-product first-evidence date is available | `IngestionRepository` | A small additive read is needed (tasks.md); until then exposure evidence is window-only and flagged |
| The demo seed has 35 days of history with deliberate gaps | `seed.py` | Too short for weekly models at defaults. A longer labelled synthetic dataset is part of the first slice |
| The daily-sales read returns an entry for **every** date, with `missing` as a status | `daily_sales.py` | The structure is already calendar-dense; masking is a state, never a deletion |

## 3. Forecasting domain

### 3.1 Target and time

- Target `D(s, p, d)`: unconstrained daily demand of product `p` in store `s` on
  business date `d`, in base units. Observable only through sales on days without
  censoring.
- `origin_date = t`: a completed local business date. `K`: the as-of instant.
- Target dates `t+1..t+H`; `h` is the horizon step. All dates are store-local
  business dates (`date`); weekday is `date.weekday()`.
- No timezone arithmetic is needed in models. The adapter converts "today" to the
  store timezone once, for the origin check.

### 3.2 Calendar-indexed series (pure function `build_series`)

**Calendar preservation.** A series is a function of calendar dates. Every date
in the window `[window_start, origin]` exists in the structure with a **state**.
A missing observation is a state of its date, not an absent row. No operation
removes a date, reorders dates, or renumbers positions. Lags, weekdays,
seasonal phase, and the alignment of target dates are always functions of dates,
never of array positions.

Day states (`DayState`):

| State | Source | Carries a number |
|---|---|---|
| `usable_positive` | `observed` with quantity `> 0` | yes |
| `usable_zero` | `observed` with quantity 0, or `observed_zero` (coverage claim) | yes (0) |
| `masked_missing` | `missing` | no |
| `masked_censored` | `possibly_censored` flag, any status | no |
| `masked_pre_exposure` | covered zero before `exposure_start` (§3.3) | no |

Precedence when several apply: `masked_censored`, then `masked_pre_exposure`,
then the status-derived state. A censored day with sales is masked; its quantity
is dropped (I-F8).

Input: `DayInput(date, status, qty: Decimal | None, censoring)` for every date of
the window (the adapter guarantees this; `build_series` raises on a missing,
duplicated, or out-of-range date), `ExposureEvidence` (§3.3), origin, unit.

Steps:

1. Assign the initial state of every date.
2. Apply the exposure rule (§3.3).
3. Profile on usable days: counts per state, `n_usable`, `n_positive`, ADI, CV²,
   class, share of zeros from coverage claims, share of usable days with
   `no_inventory_evidence`, last positive date, first and last usable date.
4. Validate: the last date is the origin; dates are consecutive; masked days have
   no number; usable values are `>= 0`; discrete series hold integers.

`TrainingSeries` is frozen; its constructor performs step 4, so a date after the
origin cannot exist (R2.5).

**Model-facing API is calendar-aware.** Models receive a `SeriesView` with
`usable()` (iterates `(date, value)` pairs, never bare values),
`value_on(date)` (a number or "not usable"), `lag_pairs(l)` (pairs `(d, d+l)`
with both usable), `days_since(date)`, and `weekday_groups()`. Models never
index an array of usable values by position.

**Equivalent representations.** The dense form (one slot per date plus a state
array) and the sparse form (window bounds plus the dated usable values) describe
the same series and must give identical output (I-F7). The test is run on both.
A representation that drops masked dates and renumbers positions is a defect, not
an equivalent form: it moves lags, shifts weekdays, and breaks alignment. It is
kept as a named fault in the fault-injection suite (§11.7).

**Classes** (on usable days): no usable day at all gives `unclassified` (implementation
finding: it is not the same as "no demand observed"); `n_positive = 0` gives
`no_demand_observed`; else
ADI `< 1.32` and CV² `< 0.49` gives `smooth`; ADI `< 1.32`, CV² `>= 0.49` gives
`erratic`; ADI `>= 1.32`, CV² `< 0.49` gives `intermittent`; else `lumpy`. ADI is
`n_usable / n_positive`, a ratio over **usable days**, so masked days do not
inflate it. CV² uses the population variance of the positive quantities.

### 3.3 Exposure, SKU age, coverage (the leading-zero problem)

The earlier design trimmed days before the first positive sale *inside the
window*. That is wrong in one direction (a slow mover whose previous sale falls
just before the window loses real zeros) and unjustified in the other (it treats a
sale date as an introduction date). This section replaces it.

Concepts, kept apart:

| Concept | Meaning | Source in the repository | Established? |
|---|---|---|---|
| SKU age / introduction date | When the store began selling the product | **None.** `Product.created_at` is when the record was created in Memreda. Supplier-terms `valid_from` is a purchasing validity period | **No.** Never inferred, never fabricated |
| Exposure evidence | A date on which the product is *known* to have been sellable | First positive sale date; first positive on-hand snapshot date. Each is an **upper bound** on the introduction date (the product existed on or before it) | Partly, as `exposure_start` |
| Availability or listing status | Whether the product was on sale on a date | None. No ranging, delisting, or planogram data | **No** |
| Store data coverage | Which dates a file claims to report completely, for all products | `coverage_record` (`all_products`) | Per store, not per product |
| Missing | No row and no coverage claim | daily-sales status | Value unknown |
| Observed zero | Explicit zero row, or no row inside a coverage claim | daily-sales status | Zero **sales** on a date the source claims complete. It cannot distinguish zero demand while stocked, an undetected stockout, or a product not yet or no longer sold |
| Intermittent demand | Many usable zero days among exposed days | class | Derived |
| No demand observed | At least the minimum usable days, all zero | gate G5 | Derived. Not the same as zero demand |

**Exposure start.** `exposure_start = min(first positive sale date, first positive
on-hand snapshot date)` over all active observations with `business_date <=
origin` at `K`. It needs a per-product read over all history, not only the window
(`ExposureEvidence`, additive ingestion read, task 10). `exposure_basis` records
how it was obtained: `all_history`, or `window_only` when the extended read is
not available yet.

Rules:

1. `exposure_start <= window_start`: nothing is masked. The product was known
   exposed before the window. Continued availability afterwards is assumed and
   cannot be verified (`availability_unknown` is stated in limitations).
2. `window_start < exposure_start <= origin`: covered zero days before
   `exposure_start` become `masked_pre_exposure`. `masked_missing` stays missing.
   Flags `leading_days_masked` (with the count) and `exposure_unestablished`.
3. No positive sale or snapshot at all: `exposure_start` is undefined, nothing is
   masked, and the series reaches gate G5 (`no_demand_observed`) when it has enough
   usable days.
4. `exposure_basis = window_only`: rule 2 applies with window-only evidence and the
   forecast carries the degraded flag `exposure_window_only`, because real earlier
   zeros may be masked.

Policy parameter `pre_exposure_policy`: `mask` (default) or `keep` (treat those
covered zeros as usable zeros). The choice is a measured trade-off, not a fact:

- `mask` removes true zero-demand days for a slow mover whose first sale in the
  data is genuinely its first sale of a long-ranged product, so the estimated rate
  is biased **upward**.
- `keep` counts days before a product existed as zero demand for a new SKU, so the
  estimated rate is biased **downward**.

The data cannot say which case applies to a given SKU. The magnitude depends on
the leading run length relative to the window, so it is reported per forecast
(`leading_days_masked`, `n_usable`). The backtest harness compares the two
policies (task 12). The default stays `mask` until that evidence exists
(decision D-F2).

If a product `listed_from` date is ever added to the catalog (not present, D-F17),
exposure becomes `max(listed_from, window_start)` for that product and the
inference above is skipped. Nothing here depends on it.

### 3.4 Outcomes: statuses, gates, reason codes

Each requested (store, product) gets exactly one **primary** result. Its
`outcome` is `produced` or `not_produced`. A produced primary also has a
**baseline** result (`produced` or `not_produced` with a reason).

#### Gate ladder (first match wins; evaluated before any model runs)

Definitions on the series after states are assigned: `span` = days from the first
date whose state is `usable_*` or `masked_censored` to the origin, inclusive (0 if
none); `n_known` = count of `usable_*` and `masked_censored` days; `recent` = the
last 7 dates.

| Gate | `reason_code` | Condition | Meaning |
|---|---|---|---|
| G0 | `unsupported_input` | Data violates the contract (non-integer value for a discrete unit, quantity above `1e12`, unknown unit) | Defect upstream of forecasting |
| G1 | `cold_start` | `span < 14` | Not enough calendar history. A new SKU and newly imported data look the same here, and the system cannot tell which |
| G2 | `stale_history` | No known day in `recent` | Recent data is absent. Upload data or choose an earlier origin |
| G3 | `censored_history` | Counterfactual: some days are censored, and the series would pass G4 (and have a usable recent day) if censored days counted as usable, yet it fails as it stands. Formally: `n_censored > 0`, `n_known >= 14`, `n_known / span >= 0.5`, and (`n_usable < 14` or `n_usable / span < 0.5` or no usable day among the `recent` days that are known) | Enough history exists, but excluding stockout-flagged days leaves too little. Censoring is the binding cause |
| G4 | `insufficient_history` | `n_usable < 14` or `n_usable / span < 0.5`, **reported only when `span >= 14`** (a shorter span is `cold_start`). `reason_detail`: `too_few_usable_days`, `low_usable_fraction`; both are listed when both hold | The span is long enough but too many days are missing or pre-exposure |
| G5 | `no_demand_observed` | `n_positive = 0` (with `n_usable >= 14`) | Sales were observed on enough days and were all zero. This is **not** a forecast of zero demand |
| M1 | `model_ineligible` | Gates passed; no candidate model passes the structural eligibility of §4.3 | `reason_detail` lists each model's reason |
| M2 | `model_failure` | At least one candidate was eligible and tried, and every one returned a typed failure or an unexpected error | `reason_detail` lists each model's failure code |

The first matching gate is the `reason_code`. **All** conditions that hold are
stored in `contributing_conditions` so a reader sees the overlap, for example a
series that is both stale and short.

#### Review of overlaps

- `cold_start` and `insufficient_history` differ by calendar **span** versus
  **usable-day count**. A product known for 200 days with 10 usable days is
  `insufficient_history`; one known for 9 days is `cold_start`.
- `censored_history` and `insufficient_history` differ by cause, tested by a
  counterfactual: would the count have sufficed without censor-exclusion?
- `censored_history` precedes `stale_history` only when recent days are known but
  all masked as censored. `stale_history` means no known day at all.
- `no_demand_observed` requires adequate usable days; otherwise the shortfall is
  reported first.
- `model_ineligible` is structural (before fitting). `model_failure` is runtime or
  post-fit validity (for example `heavy_tail_posterior`, `numeric_range`,
  `degenerate_level`, `numeric_error`, `unexpected_error`).
- Retired from the earlier draft: `insufficient_coverage` (now G4 detail),
  `insufficient_demand_events` and `no_eligible_model` (now `model_ineligible`),
  `model_failure:<code>` (code moves to `reason_detail`).

#### What each outcome means downstream

| Outcome | Forecast exists | Forecast Explorer | Simulation, optimization, recommendation |
|---|---|---|---|
| `produced` | Yes, with `flags` and `degraded` | Chart, bands, flags, provenance | May use it. Must show every `degraded` flag in its own explanation (product rule: explainability) |
| `cold_start` | No | "Only N days of data. A new product and newly loaded data look the same." | Unknown demand. Emit "no recommendation: cold start" |
| `stale_history` | No | "No data in the last 7 days." | Unknown demand. Emit "no recommendation: stale data" |
| `censored_history` | No | "N days are flagged as stockouts and excluded, leaving too little." | Unknown demand; surface the stockout evidence to the user |
| `insufficient_history` | No | "N usable days of M needed; K days missing." | Unknown demand |
| `no_demand_observed` | No | "No sales on N usable days. This is not the same as zero demand." | Unknown demand. Never treat as zero |
| `model_ineligible` | No | The per-model reasons | Unknown demand |
| `model_failure` | No | A neutral message and an incident code | Unknown demand; operators are alerted by logs of the failure code |
| `unsupported_input` | No | "Data contract problem; contact support." | Unknown demand |

**Downstream contract.** A consumer of forecasts treats every `not_produced`
product as **unknown demand**: it must not substitute zero, the last value, or a
default, and it must not omit the product from its own output. It reports the
product with the reason (R21).

Which outcomes may carry a forecast: only `produced`. A `not_produced` result has
no point or window rows (enforced by a database check, I-F21).

#### Completeness

For a run requesting `n` distinct (store, product) pairs there are exactly `n`
primary results, one per pair, whatever their outcome, and a baseline result for
each produced primary (I-F18). Duplicate request entries are rejected with 422
before any work. Unknown products are rejected with 404 for the whole request
(never partially). A product with no data at all in the window appears as
`cold_start`.

#### Flags and severity

Flags are stored as `text[]` on a produced result. Each has a fixed severity:
`info`, `caution`, or `degraded`. The result's `degraded` boolean is true when any
flag has severity `degraded`.

| Flag | Severity | Meaning |
|---|---|---|
| `params_default_unvalidated` | caution | No backtest evidence is attached to this policy version. Always present until then |
| `censored_days_excluded` | info | Stockout-flagged days were excluded (count stored) |
| `stockouts_undetectable` | caution | At least half of usable days have no inventory evidence |
| `recent_gap` | caution | Some of the last 7 days are masked |
| `leading_days_masked`, `exposure_unestablished` | caution | Pre-exposure zeros were masked; product age unknown (§3.3) |
| `exposure_window_only` | degraded | Exposure evidence was limited to the window |
| `short_history` | degraded | 14 to 27 usable days |
| `few_demand_events` | degraded | Fewer than 10 positive usable days |
| `fallback_used` | degraded | The model used differs from the requested one |
| `possibly_discontinued` | caution | Long run of zeros after the last sale |
| `intermittent_demand` | info | Class is `intermittent` or `lumpy` |
| `tail_levels_extrapolated` | caution | A tail level exceeds what the effective sample supports |
| `size_support_limited` | caution | `tsb_empirical` upper quantiles equal the largest observed size |
| `weekday_groups_disabled` | info | `negbin` fell back to one group (fewer than 8 usable days for some weekday) |
| `weekday_effect_not_modelled` | info | The model has no weekday component |
| `dispersion_clipped`, `underdispersed_clamped` | caution | The dispersion estimate hit a bound |
| `dispersion_uncertainty_ignored` | info | Dispersion is a plug-in value |
| `poisson_gamma_limit` | info | `negbin` used the Gamma–Poisson limit (estimated dispersion about 0) |
| `window_mc` | info | Window quantiles come from Monte Carlo (path count stored) |

Run status: `completed` or `completed_with_failures` (any `not_produced`
primary). Infrastructure failure writes nothing and returns problem+json.

## 4. Models

### 4.1 Initial implementation set

`seasonal_naive`, `historical_mean`, `naive`, `negbin`, `tsb_empirical`. Five pure
classes, one shared interface, no external model library.

### 4.2 Interface (pure)

```python
class ForecastModel(Protocol):
    model_id: ClassVar[str]
    version: ClassVar[str]           # bumped on any numerical change
    def eligibility(self, series: TrainingSeries, unit: SupportKind,
                    horizon: int, cfg: ModelConfig) -> Eligibility: ...
    def forecast(self, series: TrainingSeries, unit: SupportKind, horizon: int,
                 cfg: ModelConfig, rng: RandomSource) -> ForecastResult | ModelFailure: ...

@dataclass(frozen=True)
class ForecastResult:
    days: tuple[DayDistribution, ...]            # h = 1..H
    windows: tuple[WindowDistribution, ...] | None
    params: Mapping[str, JsonScalar]             # fitted values, canonical
    flags: frozenset[str]
```

`DayDistribution` exposes `quantile(p)`, `cdf(x)`, `mean`, `support`, and
`spec()` (family and parameters). The result is validated by one shared function
(`validate_result`) that checks I-F2, I-F3, I-F9, finiteness, and the grid. Models
never skip it, and persistence calls it again.

Dependencies injected: `RandomSource` only. No clock, no global state, no I/O.

### 4.3 Model eligibility matrix

The data gates G0 to G5 of §3.4 apply to every model first. The matrix is the
structural eligibility of one model on a series that passed the gates. All
thresholds are `ModelConfig` fields recorded in the config hash. `n` is
`n_usable`.

| Condition | `seasonal_naive` | `historical_mean` | `naive` | `negbin` | `tsb_empirical` |
|---|---|---|---|---|---|
| Unit support | any | any | any | **discrete only** (`each`) | any |
| Minimum `n` | 28 | 14 | 21 | 28 | 14 |
| Minimum positive usable days | 1 | 1 | 1 | 10 | 3 |
| Last usable day within | 7 days | 7 days | 3 days | 7 days | 7 days |
| Usable fraction of span | >= 0.5 | >= 0.5 | >= 0.5 | >= 0.5 | >= 0.5 |
| Residual pairs | >= 20 per needed lag | none | >= 20 per needed lag | none | none |
| Seasonal anchors | a usable same-weekday date within 3 weeks for every target | none | none | none | none |
| Weekday component | by anchor | none | none | per-weekday levels iff each weekday has >= 8 usable days, else one group | none |
| Post-fit validity | none | none | none | `a_g > 3` for every group used, finite parameters | `p_tilde` in (0, 1), at least 3 positive sizes |
| Window distributions | none (v1) | none (v1) | none (v1) | Monte Carlo cumulative samples | Monte Carlo cumulative samples |
| Sample rule | n/a | the usable days inside the last 56 **calendar** days must also number at least the minimum (not only the whole series) | n/a | n/a | n/a |
| Roles | primary, baseline | primary (last resort), baseline | comparator, baseline (slice only) | primary | primary |

Structural reason codes: `unit_not_supported`, `too_few_usable_days`,
`too_few_positive_days`, `stale_for_model`, `too_few_residual_pairs:<lag>`,
`missing_seasonal_anchor:<date>`. Post-fit failure codes (`model_failure`):
`heavy_tail_posterior`, `degenerate_level`, `numeric_range`, `numeric_error`,
`unexpected_error`.

Policies. `rule_v1` (production target; **revised and approved at the task 17
checkpoint**, ADR 0007 addendum "task 17"; **active since task 20a**):

```
primary:
  if unit discrete and series class smooth and negbin eligible and its fit succeeds -> negbin
  else historical_mean if eligible
  else not produced (reason recorded)
baseline:
  naive if the primary is historical_mean, else historical_mean
comparators (scored beside the primary in class A comparisons, never selected):
  tsb_empirical, seasonal_naive
```

- Closed weekdays: closure is never inferred. A weekday group of claimed zeros makes `negbin`
  fail with `degenerate_level`; the series falls back to `historical_mean` and the failure is
  recorded in the chain. Revisit when an operating calendar exists.
- Every candidate the policy names appears in `fallback_chain` (design 4.5), so a stored run
  shows which alternatives were eligible, not only the one selected.
- Previews compute daily forecasts only and report `windows_unavailable_reason:
  deferred_performance` until task 24 sets limits; the product limit stays 20.
  *Task 20a:* stored runs use the same configuration (no windows, same reason). Otherwise the
  model config, and with it `config_sha256` and every output hash, would differ between a
  preview and the run of the same request, breaking I-F22. Windows return for both together.
- *Task 20a:* the rule's condition is part of the policy document (`conditions:
  [["negbin", "discrete_smooth"]]`), present only for policies that have conditions, so the
  `slice_v0` document and every config hash stored under it are unchanged. Verify rebuilds the
  policy and configuration from the stored document (design 7.4).
- `params_default_unvalidated` stays on every forecast: the benchmark is synthetic and partly
  favourable to `negbin` by construction.

The draft `rule_v1` before the checkpoint routed erratic series to `negbin`, intermittent
series to `tsb_empirical`, and used `seasonal_naive` as the baseline. The synthetic benchmark
(`docs/reports/oracle-benchmark-synthetic.md`) did not support those clauses.

`slice_v0` (first slice, baselines only): the **primary** is `seasonal_naive` if eligible,
else `historical_mean`. The **baseline role** is the simpler reference: `historical_mean`, else
`naive`, and never the same model as the primary (the candidate is recorded as `skipped`).
The class A comparison set is `historical_mean` and `naive` (§6.1). A produced primary whose
baseline role has no eligible model keeps its forecast and carries the caution flag
`baseline_unavailable`; the comparison is then absent, not zero. A candidate that fails at fit time moves to the next
candidate and the move is recorded (§4.5). Policy choice is by rule, not by
performance, and both carry `params_default_unvalidated`.

### 4.4 Model specifications

#### 4.4.1 Conventions

`U` is the set of usable dates, `y(d)` the quantity on `d in U`, `t` the origin,
`d_h = t + h` the target date. **All weights are functions of calendar distance
`t - d`**, never of position among usable days. Float64 inside kernels; outputs
are quantized per §5.5. A sample from a discrete product is an integer.

Weighted empirical quantile (type 1, no interpolation): for values `x_i` with
weights `w_i` summing to 1, `Q(u) = min{x_i : sum_{x_j <= x_i} w_j >= u - 1e-12}`.
The tolerance absorbs summation error; a test pins it.

#### 4.4.2 `naive` and `seasonal_naive` (empirical residual models)

For a lag `l` in days: `E_l = { y(d + l) - y(d) : d in U, d + l in U }`, taken
over **calendar pairs**. Predictive for target `d_h` with anchor date `a`
(`a in U`, `l = d_h - a`): `Y = max(0, y(a) + e)`, `e` uniform on `E_l`.

- `naive`: `a` = the last usable date. Needs `|E_l| >= 20`.
- `seasonal_naive` (period 7): `a = d_h - 7k` with the smallest `k >= 1` such that
  `a <= t`; if `a` is not usable, try `k + 1` and `k + 2`; `l = 7k'` for the `k'`
  used. A target with no usable anchor makes the model ineligible
  (`missing_seasonal_anchor`). A masked anchor is never replaced by a neighbouring
  day or by a value from another weekday.

Distribution: a finite mixture over `E_l` (equal weights), so the quantile is the
type-1 quantile of `{max(0, y(a) + e)}`. Discrete products stay integer. Mean and
variance are those of the mixture. Because the residuals are in-sample and pairs
are fewer when days are masked, intervals reflect only observed volatility
(known limitation).

#### 4.4.3 `historical_mean`

Sample: the usable values on the calendar days `[t - 55, t]` (`L = 56`),
unweighted. Predictive for every `h`: the empirical distribution of that sample,
type-1 quantile, mean = sample mean. It is unconditional on weekday and on level
uncertainty (`weekday_effect_not_modelled`). It is a reference.

#### 4.4.4 `negbin`: Beta–negative-binomial posterior predictive

A derivation, then verification. If the verification of §11.6 fails, the model is
replaced by the plug-in model of "Plan B" below. No part of this is an unproved
heuristic except the items listed under "Approximations".

**Groups.** Let `G` be the set of groups. If every weekday has at least 8 usable
days, groups are the 7 weekdays; otherwise there is one group (`weekday_groups_disabled`).
A target day belongs to group `g(d_h)`.

**A1.** Within a group, usable days are independent given the group's parameters.
**A2.** Within the memory window, the group's mean is constant (stationarity).
**A3.** Daily counts are Gamma–Poisson: `lambda_s ~ Gamma(shape r, rate r / m_g)`,
`y_s | lambda_s ~ Poisson(lambda_s)`.

Marginally `y_s ~ NB2(m_g, phi)` with `phi = 1/r`:

```
P(y = k) = Gamma(k + r) / (Gamma(r) k!) * p^r * (1 - p)^k,   p = r / (r + m_g)
E[y] = m_g = r (1 - p) / p,    Var[y] = m_g + phi m_g^2
```

(The mixture identity is standard: integrating the Poisson pmf against the Gamma
density gives this pmf.)

**Step 1, weights.** For usable `s`, `w_s = 2^(-(t - d_s) / H_l)`, `H_l = 28`
calendar days. Per group: `n_eff,g = (sum w)^2 / sum w^2`, and tempered weights
`w'_s = w_s * n_eff,g / sum_g w` so `W_g := sum w' = n_eff,g`.

**Step 2, group means.** `m_hat_g = sum w y / sum w`. This is the weighted Poisson
pseudo-maximum-likelihood estimator. It is consistent for the mean whenever the
mean is correctly specified, whatever the variance function (Gourieroux, Monfort
and Trognon, 1984). Under A3 the mean is `m_g`, so it applies.

**Step 3, dispersion (moment estimator).** Under A1, A2 and a weighted mean,
`E[ sum w (y - m_hat)^2 ] = sigma^2 * sum w * (1 - 1/n_eff)` with `sigma^2 = m +
phi m^2`. With `k_g = n_eff,g / (n_eff,g - 1)`,

```
numerator   N = sum_g sum_{s in g} w_s [ k_g (y_s - m_hat_g)^2 - m_hat_g ]
denominator D = sum_g (sum_{s in g} w_s) * m_hat_g^2
phi_raw = N / D,    phi_hat = clip(phi_raw, 0, phi_max=10)
```

`E[k_g (y - m_hat)^2 - m_hat]` is `phi m^2` because `E[y - m]^2 = m + phi m^2` and
`E[m_hat] = m`. This is a ratio of consistent sums (Cameron and Trivedi, 1986,
use the same moment condition), consistent as `n_eff -> infinity`, **not unbiased**
in finite samples. Clipping at 0 sets `underdispersed_clamped`; at `phi_max` sets
`dispersion_clipped`. `r = 1 / phi_hat`. If `phi_hat < 1e-6`, use the
Gamma–Poisson limit below. There is **no shrinkage prior on `phi`**; the earlier
draft's `kappa`, `phi0`, and `n0` are removed because they had no derivation.
(Citations are from memory; verify before quoting externally.)

**Step 4, posterior of the level.** Parametrize each group by `p_g = r / (r +
m_g)`. The likelihood contribution of a day is proportional to `p^r (1-p)^y`
(the `Gamma(k + r) / (Gamma(r) k!)` factor does not depend on `p`). With tempered
weights, the likelihood in `p_g` is proportional to `p^(r W_g) (1-p)^(S_g)` where
`S_g = sum w' y`. Prior `p_g ~ Beta(0, 1/2)` (Jeffreys prior for a negative
binomial with known `r`, improper at 0, and the posterior is proper because
`r W_g > 0`). Posterior:

```
p_g | data ~ Beta(a_g, b_g),    a_g = r W_g,    b_g = 1/2 + S_g
```

**Step 5, predictive for a new day in group g.** Marginalizing `p_g`,
`y | data ~ BetaNB(r, a_g, b_g)`:

```
P(y = k) = Gamma(k + r) / (Gamma(r) k!) * B(a_g + r, b_g + k) / B(a_g, b_g)
P(k+1)/P(k) = (k + r)(b_g + k) / ((k + 1)(a_g + r + b_g + k))
P(0) = B(a_g + r, b_g) / B(a_g, b_g)
```

Moments for `a_g > 2`:

```
E[y]   = r b / (a - 1)
Var[y] = r b (a + b - 1)(a + r - 1) / ((a - 1)^2 (a - 2))
```

Consistency check by the law of total variance. Given `p`, `y` has mean `mu(p) =
r(1-p)/p` and variance `r(1-p)/p^2`. With `p ~ Beta(a, b)`:
`E[(1-p)/p] = b/(a-1)`, `E[(1-p)/p^2] = b(a+b-1)/((a-1)(a-2))`, and
`Var[(1-p)/p] = b(a+b-1)/((a-1)^2 (a-2))`. Therefore

```
Var[y] = r b (a+b-1)/((a-1)(a-2)) + r^2 b (a+b-1)/((a-1)^2 (a-2))
       = r b (a+b-1)(a + r - 1)/((a-1)^2 (a-2))
```

which matches the formula above. Large-sample expansion (checked by expanding
the exact expression to order `1/W`, and independently by the law of total variance
with the posterior mean shift): with `a = r W`, `b = W m_hat`, `B0 = m_hat + phi
m_hat^2`,

```
E[y]   = m_hat (1 + phi / W + O(W^-2))
Var[y] = B0 * (1 + (1 + 3 phi - phi / (1 + phi m_hat)) / W + O(W^-2))
```

The `1/W` term is the level-uncertainty contribution. It is positive, so the
predictive never collapses to a plug-in NB, and at `phi = 0` it reduces to the
exact Gamma–Poisson result `m (1 + 1/W)`. The earlier draft's moment-matched form
`m + phi m^2 (1 + c) + c m^2` agrees with this only at leading order in `1/W` and
small `phi`; the posterior-derived expression replaces it. The posterior mean
exceeds `m_hat` by about `phi / W`, which vanishes as `W` grows (tested).

**Gamma–Poisson limit (`phi_hat < 1e-6`).** As `r -> infinity` with `m` fixed,
`1 - p_g` is about `lambda / r`, and the posterior of the rate becomes
`lambda_g ~ Gamma(A_g = S_g + 1/2, B_g = W_g)`, the conjugate Poisson–Gamma
posterior under the Jeffreys prior `Gamma(1/2, 0)`. The predictive is
`NB(size A_g, p = B_g / (B_g + 1))`, mean `A_g / B_g`, variance `(A_g / B_g)(1 +
1/B_g)`. The prior `b_0 = 1/2` was chosen so the two branches agree in the limit
(tested).

**Quantiles.** `Q(u) = min{k : F(k) >= u}`. Compute `log P(0)` from `betaln`, then
extend the log-pmf by the recurrence, accumulate `F`, and stop once `F` exceeds
`0.99 + 1e-9`. If the support needed exceeds `1e7`, fail with `numeric_range`.
`scipy.stats` may be used where the same CDF-definition tests pass.

**Sampling (daily or cumulative).** Inverse transform from the counter-based
streams of §8.3. For one path and one group: `p = betaincinv(a_g, b_g, u_p)`
clipped to `[1e-12, 1 - 1e-12]`; for each day in the group `y = Q_NB(u_y; r, p)`
using `nbinom.ppf` verified against `cdf` (adjusted by at most a few steps). In
the Gamma–Poisson limit `lambda = gammaincinv(A_g, u_p) / B_g`, `y =
poisson.ppf(u_y, lambda)`. Daily marginals use the analytic BetaNB, not samples.
Cumulative demand uses §5.4.

**Parameter constraints.** `W_g > 0`, `m_hat_g > 0`, `0 <= phi_hat <= 10`,
`a_g > 3`, `b_g > 0`. Violation of `a_g > 3` returns `ModelFailure(
"heavy_tail_posterior")`: with `a <= 2` the predictive variance is infinite and
with `a <= 1` the mean is, which is a true statement about what the data supports,
not a numerical fault. The failure moves the policy to the next candidate.

**Behaviour in extremes.**

- *Low volume* (`m_hat` well below 1): `phi_hat` is noisy and often clamps to 0;
  the Gamma–Poisson branch gives a mass at 0 and small integer quantiles.
- *All zero*: unreachable (gate G5; also `n_positive >= 10`).
- *Highly overdispersed*: `phi_hat` large gives small `r`, so `a_g = W_g / phi_hat`
  is small. When `W_g <= 3 phi_hat` the model fails with `heavy_tail_posterior` and
  `tsb_empirical` or `historical_mean` takes over. A forecast with unbounded
  variance is not issued.
- *Numerics*: log-space everywhere (`gammaln`, `betaln`); cumulative sums in
  float64; the support search is bounded; all failures are typed.

**Approximations (stated, not hidden).**

1. Tempering the likelihood to `W_g = n_eff` is a heuristic (a power likelihood).
   It makes the level's posterior variance equal the sampling variance of the
   weighted mean under stationarity; it is not an exact Bayes posterior of a
   non-stationary process.
2. `phi` is plugged in; its uncertainty is not propagated (`dispersion_uncertainty_ignored`).
3. Weekday groups are estimated independently; no information is shared.
4. A2 (stationarity) and A1 (independence, no serial correlation) are assumptions
   with no trend, price, promotion, or calendar-event term.

**Plan B (if verification fails or the model proves unreliable).** Plug-in `NB2(
m_hat_g, phi_hat)` with no level uncertainty, flag `parameter_uncertainty_ignored`,
windows by independent days. It is a standard model with a known overconfidence.
The gate for choosing between them is in §11.6 and task 14.

#### 4.4.5 `tsb_empirical`: a probabilistic TSB-style model

This model is **not** TSB's point forecast. TSB (Teunter, Syntetos, Babai, 2011)
smooths the probability of demand occurrence and the size of demand and forecasts
their product. Here the same two ingredients define a full predictive distribution.

**Assumptions.** B1: on usable days occurrences `I_s = 1[y_s > 0]` are Bernoulli
with probability `p`, independent given `p`. B2: positive sizes are iid from a
distribution `G`, independent of occurrence and across days. B3: `p` and `G` are
stationary within the memory window. No weekday term, no serial correlation.

So `Y = I * X`, `P(Y = 0) = 1 - p`, and `Y | I = 1 ~ G`.

**Occurrence (calendar-time discounted Beta–Bernoulli).** Weights
`v_s = (1 - alpha)^(t - d_s)` for usable `s`, `alpha = 0.05`. `S1 = sum v I`,
`S0 = sum v (1 - I)`. Prior `Beta(1/2, 1/2)`. Posterior
`p | data ~ Beta(a_p, b_p)`, `a_p = 1/2 + S1`, `b_p = 1/2 + S0`.
Predicted occurrence probability `p_tilde = a_p / (a_p + b_p)`.

Relation to TSB. The TSB recursion `p_t = p_{t-1} + alpha (I_t - p_{t-1})` is an
exponentially weighted mean of `I` with weights `alpha (1 - alpha)^k` plus a
decayed initial value `p_0`. `S1 / (S1 + S0)` is the same weighted mean,
normalized, so there is no initial state and no initialization parameter. Weights
follow **calendar time**, so a masked day contributes nothing and a long gap
reduces the total discounted count `S1 + S0`, which widens the posterior. A
recursion that skipped masked days would freeze the decay; this one does not.
`p_tilde` is the posterior-predictive probability of occurrence on a future day:
an exact marginal, not a plug-in.

**Sizes (event-time discounted empirical distribution).** The positive usable
observations `x_1, ..., x_n` ordered by date, rank `j = 0` for the most recent,
at most the latest `K = 50`. Weights `omega_j proportional to (1 - beta)^j`,
`beta = 0.1`, normalized. `G_tilde = sum omega_j delta_{x_j}` (equal values merged).
Decay is per demand event, as in TSB's size smoothing; masked days contain no
events, so representation does not matter.

**Predictive (daily).** `P(Y = 0) = 1 - p_tilde`. For a distinct positive value
`x`, `P(Y = x) = p_tilde * G_tilde({x})`.

```
mu_G = sum omega x,   sigma_G^2 = sum omega x^2 - mu_G^2
E[Y]   = p_tilde mu_G
Var[Y] = p_tilde sigma_G^2 + p_tilde (1 - p_tilde) mu_G^2
```

(Var = E[Y^2] - E[Y]^2 = p_tilde(sigma^2 + mu^2) - p_tilde^2 mu^2.)

**Quantiles.** `Q(u) = 0` if `u <= 1 - p_tilde`, else the type-1 quantile of
`G_tilde` at level `(u - (1 - p_tilde)) / p_tilde`. Integer-valued for discrete
products, and an observed size for continuous ones.

**Sampling.** A single uniform per day: `Y = Q(u)`. Given `I = 1`, the size level
`(u - 1 + p) / p` is uniform on (0, 1), so `I` and `X` are independent as assumed.

**Parameter uncertainty and cumulative demand.** For windows, per path `j`:
`p_j ~ Beta(a_p, b_p)` and `pi_j ~ Dirichlet(kappa * omega)` over the distinct
sizes, `kappa = 1 / sum omega^2` (the effective number of size observations).
Dirichlet draws use normalized gamma variates in log space:
`log g_i = log gammaincinv(kappa omega_i + 1, u_i) + log(u'_i) / (kappa omega_i)`
(the `Gamma(a) = Gamma(a+1) U^(1/a)` boost, stable for small `a`), normalized with
log-sum-exp. Then each day `h` in the window draws one uniform and gives
`Y_{h,j} = Q_{p_j, pi_j}(u)`. Marginally `E[p_j] = p_tilde` and `E[pi_j] = omega`,
so each day's marginal is the daily predictive above. Days share `(p_j, pi_j)`, so
they are positively correlated (`Cov = Var(p mu_pi)` plus size terms); a test
compares to the analytic cases below.

Analytic cases for tests, with sizes held fixed at `G_tilde`: occurrences in `k`
days `N_k ~ BetaBinomial(k, a_p, b_p)`; `E[C_k] = k p_tilde mu_G` and `Var[C_k] =
Var(N_k) mu_G^2 + E[N_k] sigma_G^2`, with `Var(N_k) = k p_tilde (1 - p_tilde)
(a_p + b_p + k)/(a_p + b_p + 1)`.

**Cold start.** Eligible with `n_usable >= 14` and `n_positive >= 3` (gates
first). With fewer than 10 positive days: `few_demand_events` (degraded). With
fewer than 3 positives the model is `model_ineligible`; `historical_mean` (needs
one) may still apply.

**Initialization and sensitivity.** There is no initial state. Hyperparameters are
`alpha = 0.05`, `beta = 0.1`, prior `Beta(1/2, 1/2)`, `K = 50`, `N_paths = 10,000`.
These are placeholders (D-F1). The prior's weight is 1 pseudo-count against a
discounted data count `S1 + S0` of at most `1/alpha = 20`; with 14 usable days it is
`(1 - 0.95^14)/0.05 = 10.2`, so the prior is about 9% of the mass. Mass is not the whole story: a
prior mean of 0.5 pulls a rare-event probability up. In a scratch check (stationary
occurrence probability 0.2, 400 days, `alpha = 0.05`, calendar-gap-free) the sample
path gave `S1/(S1+S0) = 0.1345`, equal to the TSB recursion, and `p_tilde = 0.1519`
with the `Beta(1/2, 1/2)` prior, about 13% higher. A prior near `Beta(0.1, 0.1)`
would change it by about 3%. The prior is therefore a first-order choice for rare
items, not a detail, and is part of the required sensitivity report and of D-F1. A **sensitivity
report** is a required deliverable: `p_tilde` and the 0.5, 0.9, 0.99 quantiles on
fixtures over `alpha in {0.02, 0.05, 0.1, 0.2}`, `beta in {0.05, 0.1, 0.2}`, prior in
`{(0.1, 0.1), (0.5, 0.5), (1, 1)}`. The report is informational; the
hyperparameters change only through a pre-registered backtest (§6.5).

**Limitations.** No weekday effect; sizes limited to observed values, so the upper
tail of a single day cannot exceed the largest observed size (`size_support_limited`)
though window sums can; a stationary `G` within the memory; occurrence and size
independent (a promotion day violates this); a stockout masked as censored removes
a day from both ingredients. With `p_tilde` near 1 the model reduces to an
exponentially weighted empirical distribution.

### 4.5 Fallback semantics

The generator tries the policy's candidate list in order. For each candidate it
records `(model_id, version, status, reason)` in `fallback_chain`, where `status`
is `selected`, `ineligible`, `failed`, `skipped` (same model as the primary),
`not_applicable` (a policy condition is false, for example `rule:class_not_smooth`; the model
was not asked), `not_tried` (eligible, after the selected model, so never fitted), or
`not_evaluated` (a data gate refused the series, so no model was asked; every entry or none).
Every candidate of the role appears once, in policy order. After the selected entry nothing
is fitted: later entries are `not_tried`, `ineligible` (with reasons), `skipped` or
`not_applicable`, never `selected` or `failed` (revised at task 19; migration 0008). The first eligible model that returns a
valid `ForecastResult` is `model_used`. If `model_used != requested_model`, the
flag `fallback_used` (severity `degraded`) is set. A `ModelFailure` moves to the
next candidate; the failure is stored. There is no retry, no parameter loosening,
and no silent substitution (I-F11). If every candidate is ineligible the outcome
is `model_ineligible`; if any was eligible and all eligible ones failed, the
outcome is `model_failure`.

## 5. Mathematical contract

### 5.1 Predictive distribution

For each series and target date, a distribution `P_d` on `[0, inf)` (or on
`{0, 1, 2, ...}` for discrete products) of demand in base units. Conditional on
the training series, config, and code, `P_d` is a deterministic object. Monte
Carlo only affects `windows` of `tsb_empirical`.

### 5.2 Point estimates, quantiles, intervals

- `median = Q(0.5)`, `mean = E[P_d]`. Both are functions of the distribution.
  The API names them `median_base_qty` and `mean_base_qty`. MAE uses the median
  (the minimizer of absolute error). Bias uses the mean.
- Quantile grid `q9-v1`: `0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99`.
  Central intervals: 50% = `[q25, q75]`, 80% = `[q10, q90]`, 90% = `[q05, q95]`,
  98% = `[q01, q99]`.
- Quantile function `Q(p) = inf{x : F(x) >= p}`. Weighted empirical:
  `Q(p) = min{x_i : sum_{x_j <= x_i} w_j >= p - 1e-12}` (the tolerance absorbs
  floating-point summation error and is covered by a test).
- Tail support (R9.5): level `p` is supported if `n_eff >= 1 / min(p, 1-p)`.

### 5.3 Sampling and random streams

Samples come only from inverse-transform sampling: `x = Q(u)` with `u` from the
counter-based generator of §8.3. No library sampler is used for the bit stream. A
stream is addressed by `(series seed, label path, index)`, so a draw never depends
on how many other draws were made elsewhere. Library functions applied to `u`
(`betaincinv`, `gammaincinv`, `nbinom.ppf`, `poisson.ppf`) are deterministic for a
fixed library build; across builds they may differ in the last bits, which is why
replay across platform fingerprints is by tolerance (I-F12).

### 5.4 Cumulative demand over a window

The cumulative demand over the first `k` target days is `C_k = D_1 + ... + D_k`.
**Daily marginals do not determine the law of `C_k`.** It also depends on how the
days depend on one another, so the dependence structure is part of the model and
is stated per family.

**Stated structure (v1).**

- *Conditional independence given shared parameters.* Within a model, daily
  demands are independent *given* the model's uncertain parameters, and those
  parameters are shared across days of the window. Sharing makes days positively
  correlated: when the level is high for one day it is high for others.
- `negbin`: days in one group share `p_g` (so all days of a weekday group, or all
  days when there is one group). Different weekday groups have independent `p_g`
  because they are estimated from disjoint data. Given `p_g`, days are independent
  `NB(r, p_g)`.
- `tsb_empirical`: all days share `(p, pi)` (occurrence probability and size
  distribution). Given them, occurrence and size are independent, and days are
  independent.
- *Baselines*: no joint distribution is defined, so **windows are unavailable**
  (`window_unavailable: no_joint_distribution`). Consumers must not build a window
  from baseline daily quantiles.
- *Not modelled*: serial correlation of demand (stockout recovery, pay days,
  weather), correlation with other products, correlation between occurrence and
  size. Positive serial correlation would make real window variance larger than
  stated; substitution between products would make portfolio sums smaller than
  independence implies. Forecasts are **per SKU**: a consumer that needs a joint
  distribution across SKUs (budget-level risk) must define its own cross-SKU
  dependence; v1 gives each SKU its own independent random stream, which is an
  independence assumption, not a finding.

**Construction.** For `N = 10,000` paths `j`:

1. Draw the shared parameters once per path from their streams
   (`negbin`: `p_{g,j}` per group; `tsb_empirical`: `p_j`, `pi_j`).
2. For each day `h = 1..H` draw one uniform from its own stream `("win","day",h)`
   (index `j`) and compute `D_{h,j}` by inverse transform given the path's
   parameters.
3. Form running sums `C_{k,j} = sum_{h<=k} D_{h,j}` for all `k` along the **same**
   path.

**Window quantiles are the type-1 quantiles of `{C_{k,j}}_j`.** They are never
computed by adding daily quantiles. A sum of quantiles is not the quantile of the
sum. Counterexample used in tests: `D_1, D_2` independent Bernoulli(0.2). The daily
0.8-quantile is 0, so the sum of quantiles is 0; but `P(C_2 = 0) = 0.64 < 0.8`, so
the window 0.8-quantile is 1. For continuous independent variables the sum of
quantiles overstates instead. The window **mean** is the analytic sum of daily
means (linearity, I-F10), not the Monte Carlo mean.

**Consequences.**

- `k = 1` equals the daily marginal up to Monte Carlo error. For `negbin` the
  daily marginal is analytic (BetaNB); the test compares it with the one-day
  window.
- Because windows share paths, `C_{k,j}` is nondecreasing in `k` for every path
  (demands are nonnegative), so window quantiles are nondecreasing in `k`
  (I-F19). Adding days to the horizon does not change earlier windows, because
  each day's stream is addressed by `h` and not by `H`.
- Monte Carlo error: the empirical level of a quantile has standard deviation
  `sqrt(u(1-u)/N)` in probability units (for example 0.005 at `u = 0.5` with
  `N = 10,000`). A level `u` is reported as supported only when
  `N * min(u, 1-u) >= 100`, which holds for 0.01 and 0.99 at `N = 10,000`.
  `mc_paths` is stored with every window and the flag `window_mc` is set.
- Closed-form window variances (for `negbin`, §4.4.4; for `tsb_empirical` with fixed
  sizes) are **test oracles** and are not used to produce stored windows.

*Implementation notes (task 16).*
- `negbin`: one group at a time. A group's paths share `p_g`, so each path's NB CDF is
  tabulated once (up to the `1 - 1e-7` quantile of the highest-mean path, at most 256
  columns) and reused for every day of the group; `Q(u) = min{k : F(k) >= u}` is read from
  the table. A draw beyond the table, or a group needing more columns, uses `nbinom.ppf`
  checked against `nbinom.cdf`. Plan B has one shared table (independent days).
- `tsb_empirical`: `kappa` is the effective number of size **events**,
  `(sum w_j)^2 / sum w_j^2` over the event weights `(1 - beta)^j`, and the Dirichlet is over
  the distinct sizes with parameters `kappa * omega_i`. The boost uniform `u'_i` has its own
  stream `("win", "size_boost", i)`.
- Sums are exact integers (whole units, or micro-units for continuous products).
- `ModelConfig.windows` (recorded in the config hash) turns windows off; the evaluation
  harness does so because it scores daily marginals only.
- Output hash: results with windows use `fcast-output-v2` (v1 plus one line per window);
  baselines keep `fcast-output-v1` unchanged.

Analytic oracle for `negbin`, for `n_g` days of group `g` in the window:

```
E[C_k]   = sum_g n_g r b_g / (a_g - 1)
Var[C_k] = sum_g [ n_g * r b_g (a_g+b_g-1) / ((a_g-1)(a_g-2))
                 + n_g^2 * r^2 b_g (a_g+b_g-1) / ((a_g-1)^2 (a_g-2)) ]
```

(from `Var(S | p) = n_g r (1-p)/p^2` and `Var(E[S | p]) = n_g^2 r^2 Var((1-p)/p)`;
groups independent).

### 5.5 Numerical rules

- Decimal to float only inside kernels. Quantities above `1e12` base units give
  `unsupported_input` (float64 holds integers exactly to about 9e15; the margin
  protects sums over 366 days).
- Sums use `math.fsum` or compensated numpy sums. Comparisons against probabilities
  use the stated epsilon.
- Kernels run with floating-point errors raised (`numpy.errstate(all="raise")` once
  numpy is present); a `FloatingPointError` becomes `ModelFailure("numeric_error")`.
- Output: `Decimal(repr(float))` quantized to 6 places with `ROUND_HALF_EVEN`; the
  monotonicity check is re-applied afterwards (rounding is monotone). Discrete values
  are exact integers.
- Guards: `m_hat < 1e-6` gives `degenerate_level`; a mean above `1e9` or a support
  search beyond `1e7` gives `numeric_range`.
- Memory: windows hold `N x H` integers per series (about 2 MB at `H = 28`);
  paths are generated per series and discarded.

### 5.6 Bias and uncertainty representation

Bias is measured, not corrected, in v1. No post-hoc bias adjustment or conformal
recalibration is applied. If evaluation shows systematic bias or miscalibration,
the response is a new model version or policy version with a backtest id, not a
silent adjustment.

## 6. Evaluation design

### 6.1 Evidence classes and backtest protocol

`recorded_at` is the instant a batch was committed in Memreda. It is **not** the
time the retailer could have known the observation. History imported in one go
all has `recorded_at` of that import. Therefore "what we would have known at the
origin" cannot be read back for backfilled history. Three evaluations answer three
different questions, and a result always states which one it is
(`evidence_class`, I-E11).

| | **A. Statistical rolling-origin** (`A_statistical_rolling_origin`) | **B. Knowledge-time replay** (`B_knowledge_time_replay`) | **C. Forward prospective** (`C_prospective`, live scores) |
|---|---|---|---|
| Question | How does the model forecast later days from earlier days of this data, as it is known now? | What would Memreda have produced at each origin, given what it had actually been told by then? | How did forecasts that were stored before the actuals existed perform? |
| Data used at origin `t_k` | One read at `K_eval`, truncated to `business_date <= t_k` | A read at `K_k`, the knowledge time at the end of day `t_k` (plus a configured lag) | The stored forecast, unchanged |
| Needs | Any imported history | History that was imported **progressively** (for example daily uploads), so `recorded_at` tracks real arrival | Time. Forecasts stored by the persistence milestone, and later actuals |
| Actuals | Same read at `K_eval` | Read at a later `actuals_as_of` (target end plus a maturity lag, default 7 days) | Read at `scored_as_of` |
| Optimism | **Yes.** Training data is more complete than it was at the time: days that were missing then may be covered zeros now through later coverage claims, late rows are present, retractions are applied | Low, if arrival timestamps are real | None for the question asked |
| Refusal | Never refused | Refused for an origin that is not reconstructable (below); never downgraded to A | n/a |

**Reconstructability (class B).** For origin `t_k` take `K_k = end of local day
t_k + origin_lag` (default 06:00 next local day), which must be earlier than now.
Compute `known_fraction`: the share of the training window's dates whose active
observation or coverage claim has `recorded_at <= K_k`. The origin is
reconstructable only if `known_fraction >= min_known_fraction` (placeholder 0.8,
D-F18). A non-reconstructable origin is excluded from metrics and counted as
`knowledge_time_unreconstructable`. If no origin qualifies, the backtest is
refused with 422 `knowledge_time_unreconstructable`. Class B is **never** silently
replaced by class A.

*Implementation note (task 12).* The denominator of `known_fraction` is the number of
training days known **now** (as of the request's `K`), not the window length. A day that is
still missing today was not lost by the replay, and counting it would make any store with
POS downtime unreconstructable. Actuals are read as known at `A_k` = the day after the last
target + `maturity` (default 7 days); an origin with `A_k > K` is excluded as
`actuals_not_mature`, and if every origin is excluded without an unreconstructable one the
code is `no_scorable_origin`. A batch retracted after `K_k` still counts as known at `K_k`,
so `known_fraction` can exceed 1; that is what was known then. Exposure evidence for a class
B fold is read at `K_k` and limited to dates up to the origin.


#### Claims matrix

| Claim | A | B | C | Notes |
|---|---|---|---|---|
| The implementation recovers a known generating process | Synthetic data only | n/a | n/a | A property of the code, not of retail data |
| Model X ranks above baseline on this dataset | **Valid but optimistic** | Valid if reconstructable | Valid | State the class. A is the first screen, not the proof |
| Prediction intervals are calibrated at level L | **Optimistic**, and conditional on complete data | Valid for reconstructable origins | Valid | Discrete support makes coverage at least nominal; compare with the model-implied hit rate |
| Absolute error (WAPE, MAE) a user should expect in production | **Cannot be claimed** | Valid with caveats | Valid | A understates error from late and missing data |
| Accuracy for new products or cold start | **Cannot be claimed** | Cannot | Cannot | Those series are not forecast |
| Accuracy in promotions, holidays, festive peaks | **Cannot be claimed** | Cannot | Only if the period was observed | No such data or features exist; history is shorter than a year |
| Forecasts reduce stockouts, waste, or cost | **Cannot be claimed** | Cannot | Cannot | Needs simulation and a counterfactual decision evaluation, out of scope |
| Performance generalizes to other retailers | **Cannot be claimed** | Cannot | Cannot | One tenant is one sample |

Class C is the only one free of the knowledge-time limitation. It accumulates
slowly; a decision on a policy version that needs C evidence must say how much
time and how many scored targets it needs (D-F13).

**Rolling-origin protocol (shared).**

1. One read of daily sales covering `[first_origin - W + 1, last_origin + H]` at the
   knowledge time of the class (A: `K_eval`; B: per origin `K_k` for training and a
   later `actuals_as_of` for actuals). Chunked in the application (366-day reads),
   all at the stated knowledge times.
2. Origins `t_1 < ... < t_n`, spacing `s` (default 7), with `t_n + H` inside the data.
3. For each origin and series: `build_series` on the data with
   `business_date <= t_k` (class A: a prefix of the full calendar series; the later
   dates are removed from the series object, not hidden by a flag), then forecast
   with each eligible model.
4. Targets `t_k + 1 .. t_k + H`, all after every training date (I-E1).
5. Every target day is placed in one stratum (§6.3); `missing` actuals are excluded
   and counted; censored actuals are reported separately (I-E3, I-E4).
6. Every model is scored on the identical (series, origin, target) set as the
   baseline (I-E9).

Limitation **L-E1** (class A): all of the above is pseudo-out-of-sample in
knowledge time. A and the optimism notice are part of the stored record and of
every UI screen that shows a metric.

### 6.2 Metric definitions

Let target `i` have actual `y_i >= 0` (known, usable), median `m_i`, mean `u_i`, and
quantiles `q_i(p)`.

- Absolute error `|y_i - m_i|`. Signed error `e_i = u_i - y_i` (positive means
  over-forecast).
- **MAE** = mean of `|y_i - m_i|` over the group.
- **WAPE** = `sum |y_i - m_i| / sum y_i`. If `sum y_i = 0`: `null`,
  `reason = "zero_actuals"` (I-E6).
- **Bias** = mean of `e_i` (units). **Relative bias** = `sum e_i / sum y_i`, `null`
  with the same rule.
- **MASE** per series-origin: `|y_i - m_i| / scale`, `scale` = mean of
  `|x_s - x_{s-7}|` over pairs of usable days in the training window. `null` if
  fewer than 14 pairs or `scale = 0`. Aggregate = mean over targets with a defined
  scale. Reported only for classes `smooth` and `erratic`.
- **Pinball** at level `p`: `rho_p(y - q) = max(p (y - q), (p - 1)(y - q))` per
  target. **Mean pinball** = average over targets and the 9 levels. **wQL(p)** =
  `2 sum rho_p / sum y` (null when `sum y = 0`), reported per level.
- **Interval coverage** for nominal `a` with `[lo, hi]`: share of targets with
  `lo <= y <= hi`. **One-sided hit rate** at `p`: share with `y <= q(p)`.
- **Reliability table**: for each level, hit rate with a Wilson 95% interval and
  `n`. For discrete support the hit rate is expected to be at least `p`; the report
  states it and does not call over-coverage a defect by itself.
- Each aggregate also returns `n_targets`, `n_missing_excluded`, `n_censored`
  (reported separately) and `n_undefined` (metric not defined).
- Cross-series aggregates are ratios of sums (I-E7). A mean of per-series ratios
  is available only under the label `mean_of_series_ratios`.

### 6.3 Strata and sparse handling

Each target is in exactly one stratum (I-E10): `uncensored_confirmed`,
`uncensored_unverified`, `censored`, `missing`. Headline metrics use the first two,
reported both pooled and separately. Metrics are further grouped by series class,
model, baseline model used, and horizon bucket (1-3, 4-7, 8-14, 15-28). Groups with
fewer than `min_scored_points = 200` targets show counts only. Sparse classes get
pinball, coverage, bias, and pooled WAPE; no MASE.

A model that is ineligible at an origin contributes an `ineligible` count, not a
score and not a zero. Comparisons are over the intersection of targets scored by
both the model and its baseline (I-E9), and the size of that intersection relative
to all targets is reported.

### 6.4 Comparing against baseline

- `skill = 1 - sum pinball_model / sum pinball_baseline` over the common targets
  (pooled, dominated by volume).
- `geo_ratio = exp(mean_series log(pinball_model_series / pinball_baseline_series))`
  over series with both losses `> 0` (volume-neutral).
- Intervals: seeded block bootstrap, resampling series and, within a series,
  blocks of consecutive origins (block length = `ceil(H / s)`) to respect
  overlap between folds. 2,000 resamples. Resampling uses its own `RandomSource`.

### 6.5 Pre-registered decision rule (D-F13)

A backtest config fixes before the run: models, grid of hyperparameters (if
tuned), strata, and the rule. v1 default rule, to be set at the evidence gate:
a model is "better than baseline" for a stratum if `skill > 0` with the bootstrap
interval excluding 0, the 80% and 90% interval coverage are each within a stated
tolerance of nominal on `uncensored_confirmed` targets, and `n_targets >=
min_scored_points`. The tolerances are not fixed here because choosing them without
data would invent evidence. Hyperparameters are tuned on early origins and the rule
is evaluated on later origins (a time split, never shuffled).

### 6.6 Scoring stored forecasts (R17, evidence class C)

Scoring selects stored forecast points whose target dates are all `<= ` the latest
date with data at `scored_as_of`, reads actuals at that `as_of`, applies §6.2, and
appends rows keyed `(forecast_series_id, target_date, scored_as_of)`.

## 7. Persistence and provenance

### 7.1 Schema `forecasting` (migration 0006, sketch)

All tables: `tenant_id` FK `core.tenant`, RLS on `app.tenant_id`, composite
`(tenant_id, id)` keys like the existing modules, app role INSERT and SELECT only,
and a trigger rejecting UPDATE and DELETE (as the ledger, migration 0002).

```sql
forecast_run (
  id uuid PK, tenant_id, store_id, client_request_id uuid NOT NULL,
  origin_date date NOT NULL, horizon_days smallint CHECK (horizon_days BETWEEN 1 AND 28),
  as_of timestamptz NOT NULL, generated_at timestamptz NOT NULL,   -- injected Clock
  requested_by text NOT NULL, actor_kind text NOT NULL,
  policy_id text NOT NULL, policy_version text NOT NULL,
  config jsonb NOT NULL, config_sha256 char(64) NOT NULL,
  quantile_grid text NOT NULL CHECK (quantile_grid = 'q9-v1'),
  seed bigint NOT NULL,
  code_version text NOT NULL, lock_sha256 text NOT NULL,           -- 'unknown' allowed, flagged
  platform jsonb NOT NULL,                                          -- python, numpy, scipy, arch
  status text NOT NULL CHECK (status IN ('completed','completed_with_failures')),
  series_requested int NOT NULL, series_produced int NOT NULL,
  data_origin text NOT NULL CHECK (data_origin IN ('live','demonstration')),
  run_sha256 char(64) NOT NULL,
  UNIQUE (tenant_id, client_request_id) )

forecast_series (
  id uuid PK /* the forecast id */, tenant_id, run_id, store_id, product_id,
  role text CHECK (role IN ('primary','baseline')),
  outcome text CHECK (outcome IN ('produced','not_produced')),
  reason_code text CHECK (reason_code IN ('unsupported_input','cold_start','stale_history',
    'censored_history','insufficient_history','no_demand_observed','model_ineligible','model_failure')),
                                                      -- NOT NULL iff not_produced
  reason_detail jsonb, contributing_conditions text[],  -- per-model reasons, all gate conditions that held
  exposure jsonb NOT NULL,                              -- exposure_start, exposure_basis, pre_exposure_policy
  degraded boolean NOT NULL,                            -- any flag of severity 'degraded'
  requested_model text NOT NULL, model_id text, model_version text,
  model_params jsonb, fallback_chain jsonb NOT NULL,
  base_unit text NOT NULL, is_discrete boolean NOT NULL,
  series_class text NOT NULL, data_summary jsonb NOT NULL,
  quality_flags text[] NOT NULL,
  input_sha256 char(64) NOT NULL, input_format text NOT NULL,   -- 'fcast-input-v1'
  input_batch_ids uuid[] NOT NULL, series_seed bigint NOT NULL,
  output_sha256 char(64),                              -- NOT NULL iff produced
  windows_unavailable_reason text CHECK (windows_unavailable_reason IN
    ('no_joint_distribution','deferred_performance','disabled_by_config')),
                                                      -- NULL iff windows were stored
  value_kind text NOT NULL DEFAULT 'estimated' CHECK (value_kind = 'estimated'),
  UNIQUE (run_id, store_id, product_id, role) )
-- Policy-agnostic by requirement (task 17 checkpoint): policy_id, policy_version and the
-- policy's canonical definition (inside config, hashed in config_sha256) identify the rule;
-- fallback_chain holds every candidate with its status and reasons (design 4.5); reason_code
-- keeps the data-gate reasons (insufficient evidence), model_ineligible and model_failure
-- apart. Nothing in the schema names slice_v0 or rule_v1.

forecast_point (
  forecast_id uuid, tenant_id, target_date date, horizon_step smallint,
  is_discrete boolean NOT NULL,
  q0010 numeric(24,6), q0050 ..., q0100 ..., q0250 ..., q0500 ..., q0750 ...,
  q0900 ..., q0950 ..., q0990 ..., mean_base_qty numeric(24,6) NOT NULL,
  distribution_spec jsonb NOT NULL,                    -- family + parameters
  CHECK (0 <= q0010 AND q0010 <= q0050 AND ... AND q0950 <= q0990),
  CHECK (NOT is_discrete OR (q0010 = trunc(q0010) AND ... )),
  PRIMARY KEY (forecast_id, target_date) )

forecast_window (
  forecast_id uuid, tenant_id, window_days smallint,   -- window = [origin+1, origin+k]
  same quantile columns and CHECKs, mean_base_qty numeric(24,6) NOT NULL,
  window_method text NOT NULL CHECK (window_method = 'mc_cumulative_samples'),
  mc_paths int NOT NULL CHECK (mc_paths >= 10000),
  PRIMARY KEY (forecast_id, window_days) )
```

The `NOT NULL iff` rules are CHECK constraints. A `BEFORE INSERT` trigger on
`forecast_point` and `forecast_window` rejects rows whose series is `not_produced`
(I-F21). A deferred constraint trigger on `forecast_run` checks that the number of
primary series rows equals `series_requested` (I-F18). Horizon step equals
`target_date - origin_date` and a CHECK ties them through the run row via a
composite FK carrying `origin_date`.

*Implementation notes (task 18, migration 0006).* The sketch above was refined:
`forecast_series` also carries `store_id`, `origin_date`, `horizon_days` (from the run, by a
composite foreign key), `position` (request order) and a generated `has_windows`, so points
and windows can reference `(id, outcome = 'produced')` and `(id, has_windows = true)` and the
rules hold without triggers; `forecast_run` has `run_flags`. The chain rules are the CHECK
`forecasting.chain_is_valid`. Completeness is a deferred constraint trigger
(`forecasting.check_run_complete`) on runs and series. Windows also store `dependence` and
`unsupported_levels`.
Migration 0007 makes the JSON checks NULL-safe (a CHECK accepts NULL): every field is tested
with `jsonb_typeof(...) IS [NOT] DISTINCT FROM`. The policy definition in `config` must carry
`primary_candidates` and `baseline_candidates`; at commit each chain must list exactly the
candidates of its role **in that order**, because order is fallback priority and the chain is
the execution history of that policy.

### 7.2 Input hash (`fcast-input-v1`)

SHA-256 over lines, each a canonical JSON array terminated by `\n`:

```
["hdr","fcast-input-v1",<store_id>,<product_id>,<base_unit>,<origin_date>,<horizon>,
 <exposure_start|null>,<exposure_basis>,<pre_exposure_policy>]
["d","2026-03-01","usable","12","no_inventory_evidence"]
["d","2026-03-02","missing",null,"no_inventory_evidence"]
["d","2026-03-03","censored",null,"possibly_censored"]
["d","2026-03-04","pre_exposure",null,"no_inventory_evidence"]
```

Quantities are canonical plain decimal text (`decimal_str`, as ingestion's
`result_sha256`). The hash covers **every date** of the window with its state (the calendar is
preserved, so masked days are present as masked), the exposure fields, and the
policy. A change of status, a changed censoring flag, or a different exposure
basis changes the hash. A censored day's quantity is not hashed (it is not used). A golden value is
pinned in a unit test; changing the format needs a new format version, as the
ingestion encoding rule states.

`output_sha256`: the same style over all points and windows (quantile strings,
mean string, spec JSON). `run_sha256`: over header fields, `config_sha256`, and the
ordered `(store, product, role, input_sha256, output_sha256)` list.

### 7.2a Request identity and run integrity (task 19)

Two hashes with different jobs. `request_sha256` decides whether two submissions are the same
request; `run_sha256` covers what was stored. `content_sha256` (`fcast-content-v1`, above) is
the preview-equivalence hash (I-F22). All three are stored on `forecast_run`.

**canon-v1 values** (`core/canonical.py`, `canonical_value`). Every hashed value is first
normalised so its JSON text is fully specified:

| Python value | canon-v1 |
|---|---|
| `None`, `bool` | JSON `null`, `true`, `false` |
| `int` | integer, \|n\| < 2^63, else refused |
| `float` | **refused** (decimal text is implementation-defined) |
| `Decimal` (finite) | string, `decimal_str`: no exponent, no trailing zeros, `"-0"` -> `"0"` |
| `Fraction` | string `"numerator/denominator"`, lowest terms |
| `str`, dict keys | Unicode NFC; keys must be strings and stay distinct after NFC |
| `datetime` | timezone-aware only; UTC, `YYYY-MM-DDTHH:MM:SS.ffffffZ` |
| `date` | `YYYY-MM-DD` |
| `UUID` | lowercase, hyphenated |
| `StrEnum` | its value |
| `list`, `tuple` | array in order; sets refused |

The text is then `canonical_json`: keys sorted by code point, no whitespace, every non-ASCII
character escaped as `\uXXXX` (UTF-16 pairs above U+FFFF), no NaN. A hash is SHA-256 over
one such JSON value per line, each followed by `\n` (`sha256_canonical_lines`). Changing any
rule needs a new version (`canon-v2`) and new format names.

**`fcast-request-v1`**: lines `["hdr","fcast-request-v1","canon-v1"]`, `["tenant", id]`,
`["store", id]`, `["products", [ids in requested order]]`, `["origin", date]`,
`["horizon", n]`, `["as_of", requested instant or null]`, `["seed", n]`,
`["policy", policy_id]`. These are the request fields that change the computation, plus the
tenant, as sent: `as_of` is what was requested, not the resolved knowledge time, and the
product order is the order of the stored series. Server configuration is not included; it is
recorded in the run (`config`, `config_sha256`), so a retry after a configuration change is
still the same request and returns the stored run.

**Idempotency.** Per tenant and `client_request_id`. Lookup before any computation: a stored
run with the same `request_sha256` is returned (`created: false`); another fingerprint is 409
`client_request_mismatch`. A key in another tenant is unrelated. When two submissions race,
the unique constraint keeps one; the loser (unique violation, or its lock wait timing out)
reads the winner and judges it by the same fingerprint rule.

**`fcast-run-v1`**: lines `["hdr","fcast-run-v1","canon-v1"]`, `["run", {fields}]`, then for
each series in request order `["s", position, {fields}]` followed by its points
`["p", position, {fields}]` and windows `["w", position, {fields}]`. Included: every stored
field of the run (store, client request id, origin, horizon, `as_of`, requested by, actor
kind, policy id and version, `config` with the policy definition, `config_sha256`, seed, code
version, lock hash, platform, run flags, status, counts, data origin, `request_sha256`,
`content_sha256`) and of each series (product, role, outcome, reason and detail, contributing
conditions, exposure, degraded, requested and selected model and version, model parameters,
the fallback chain with statuses and reasons, unit, series class, data summary, quality flags,
input hash and batch ids, series seed, output hash, windows reason), point (target date,
step, nine quantiles, mean, distribution spec) and window (length, quantiles, mean, method,
paths, dependence, unsupported levels). Excluded: `run_sha256` itself; the run id and
forecast ids, surrogate keys drawn at write time (series are referenced by position
instead); `generated_at`, the wall-clock instant of computation, which is stored but is not
part of what was computed. Every stored JSON field is canon-v1 text, so the hash recomputed
from a run read back equals the stored one.

### 7.3 Config hash

`ForecastConfig` (policy id and version, window, horizon, grid, every model
threshold and parameter, model versions) is canonical JSON (sorted keys, no
whitespace, ASCII). Any default change changes the hash.

### 7.4 Replay (R13.6)

`POST /forecast-runs/{id}/verify` re-reads inputs at the stored `as_of`, rebuilds
series, checks `input_sha256` (a mismatch means the as-of invariant I-D11 or the
adapter broke), recomputes, and compares `output_sha256`. Result: `match`,
`match_within_tolerance` (platform fingerprint differs; compared at six places with
`|diff| <= 1e-6` relative, integers exact), or `mismatch` with the first differing
field. It writes nothing.

### 7.5 Schema `evaluation` (migration 0009, sketch)

`backtest` (config, `evidence_class` in `A_statistical_rolling_origin` or
`B_knowledge_time_replay`, `K_eval` or the per-origin knowledge times, models,
origins, reconstructability counts, seed, status, code version, lock hash, data
origin, the L-E1 notice code), `backtest_point` (one row per
backtest, fold origin, series, model, target date with the same quantile columns,
actual status, censoring stratum, actual quantity or null, series class,
horizon step), `backtest_metric` (backtest id, group key as jsonb, metric name,
value or null, `null_reason`, `n_targets`, `n_undefined`), and `live_score`
(forecast id, output hash, target date, `scored_as_of`, `evidence_class =
C_prospective`, actual status, stratum, actual, pinball per level, hit flags). All insert-only for the app role. Evaluation
references forecasts by id and `output_sha256` without a foreign key across schemas
(module isolation).

### 7.6 Volume

Per run: `series x 2 roles x H` points. 100 products at H = 28 is 5,600 point rows
plus up to 5,600 window rows (production model only). Retention and partitioning
are deferred (D-F8). Backtest points are larger (`series x models x origins x H`);
a backtest has a documented size cap measured in task 24.

## 8. Architecture

### 8.1 Module layout (follows existing conventions)

```
memreda/core/
  random.py        # RandomSource protocol, SplitMix64, spawn(key)
  runmeta.py       # RunMetadata: code version, lock hash, platform fingerprint (ports)
  canonical.py     # canonical JSON + sha256 helpers (shared with ledger later)
memreda/forecasting/
  api.py           # public: DTOs, generate_series(), distribution_from_spec(), repository Protocol
  domain/
    series.py      # DayInput, TrainingSeries, build_series, profile, classify
    quantiles.py   # grid, type-1 helpers, validation
    distributions.py # NegBinomial, WeightedEmpirical, ZeroInflatedEmpirical, ResidualEmpirical
    eligibility.py # matrix as data, reason codes
    policy.py      # rule_v1, fallback chain
    models/        # naive.py seasonal_naive.py historical_mean.py negbin.py tsb.py
    hashing.py     # fcast-input-v1, output hash
    config.py      # ForecastConfig, ModelConfig (Pydantic, frozen)
  persistence/     # SQLAlchemy Core tables, repository
memreda/evaluation/
  api.py
  domain/          # folds.py metrics.py strata.py calibration.py compare.py bootstrap.py
  persistence/
memreda/application/forecasting.py   # ForecastingService: orchestration, I/O, transactions
memreda/application/evaluation.py    # backtests and live scoring
memreda/web/forecasting.py, web/evaluation.py
```

The repository has no per-module `http/` or `services/` packages; routers live in
`memreda/web` and use cases in `memreda/application`. This design follows what
exists, not the aspirational layout in `architecture.md`.

### 8.2 Boundaries and dependencies

- `forecasting.domain` imports only `core`, numpy, scipy, the standard library.
  It does not import `ingestion`, `catalog`, `evaluation`, or any adapter. A new
  import-linter contract forbids `memreda.forecasting` from importing
  `memreda.ingestion` and `memreda.catalog`; another forbids `memreda.evaluation`
  from importing `memreda.ingestion` and `memreda.catalog`.
- `evaluation` imports `forecasting.api` (models, `build_series`, distributions)
  and `core`. It never writes to the forecasting schema (separate repository
  port with no forecasting write methods).
- `application` composes: `ingestion` (daily sales as-of), `catalog` (base unit,
  store timezone), `forecasting`, `evaluation`.
- `domain` purity is also enforced by an AST test banning `datetime.now`,
  `time.time`, `random`, `numpy.random`, `uuid.uuid4`, `os.environ`, `open(` under
  `forecasting/domain` and `evaluation/domain`. Import-linter cannot express this.
- Domain-purity contracts remain as they are. numpy and scipy are allowed in
  domain code; they are numerical kernels, not frameworks.

### 8.3 Randomness (counter-based)

`RandomSource` is a **stateless** generator addressed by index:
`u(j) = (((mix64(seed + (j + 1) * GAMMA)) >> 12) + 0.5) / 2**52`, uniform on the
open interval (0, 1). `GAMMA = 0x9E3779B97F4A7C15`, `mix64` is the SplitMix64
finalizer (`x ^= x >> 30; x *= 0xBF58476D1CE4E5B9; x ^= x >> 27; x *= 0x94D049BB133111EB;
x ^= x >> 31`, 64-bit wraparound). `uniforms(start, n)` returns `u(start .. start+n-1)`.
Only 52 bits are used: with 53 bits the top value `(2^53 - 1 + 0.5) / 2^53` rounds to
exactly 1.0 in float64 (found by a test during implementation). `spawn(*key)` returns a
new source whose seed is the first 63 bits of `SHA-256(seed_be8 || canonical_json(key))`
(63 so it fits PostgreSQL `bigint`).

Stream map. The series stream is `spawn(run_seed, store_id, product_id, role)`
(I-F12). Within it, labelled children: `("win","level",group)`, `("win","day",h)`,
`("win","size",i)`, `("boot", ...)` for evaluation. A draw never depends on how many
draws were made elsewhere, on `H`, or on processing order.

The first slice implements the scalar form in plain Python integers (used by the
seeded bootstrap). The probabilistic-model milestone adds a numpy `uint64`
implementation of `uniforms` with wraparound arithmetic; a test requires it to equal
the scalar form exactly.

Why not numpy `Generator`: NEP 19 guarantees bit-stream stability for bit generators,
not for `Generator` methods. Why not `random.Random`: `random()` is stable but derived
methods have changed between Python versions. Inverse-transform sampling needs only
uniforms. Golden vectors pin the first values of a fixed seed and of one `spawn`.

### 8.4 Application flow (`ForecastingService.create_run`)

1. Role check (analyst or admin). Validate request shape, horizon, products
   (1..100), `client_request_id`.
2. If a run with `(tenant, client_request_id)` exists, return it (200).
3. Resolve `K = resolve_knowledge_time(clock.now(), as_of)`. Check
   `origin_date < store-local today`.
4. Read: one `IngestionService.daily_sales(actor, store, products, start, end, K)`
   call (it takes the shared store lock and returns entries at `K`), plus the
   catalog read of base units. Additive ingestion reads: the coverage batch id
   (slice) and per-product exposure evidence (later milestone).
5. Build series, generate (pure, outside any transaction), build records and hashes.
6. One write transaction: insert run, series, points, windows. A unique violation on
   `client_request_id` (concurrent retry) returns the existing run.

Reading and writing are different transactions, which is safe: all reads use a fixed
`K`, and any later commit has `recorded_at > K` (store-level strictly increasing
logical time, I-D11).

### 8.4a Preview flow (first slice, nothing is stored)

`POST /forecast-previews` runs steps 1 and 3 to 5 of §8.4 and returns the series
results, comparison, and provenance **without writing**. `persisted: false`. The
response carries `content_sha256` over the run header, config hash, and each
series' `input_sha256` and `output_sha256`. Because reads use a fixed `as_of`
(I-D11) and streams are keyed, repeating the request with the same `as_of` returns
the same `content_sha256`. A later persisted run of the same request carries the
same `content_sha256` (I-F22), so a preview is a recomputable, content-addressed
artifact, not a record. Limits for previews are small (at most 20 products, 8
comparison origins).

### 8.5 Failure isolation

A failure in one series (`ModelFailure` or an unexpected exception caught at the
series boundary and converted to `model_failure:unexpected`, with the exception
class logged without data) does not abort the run. Programming errors in shared
code still fail the request (500) and write nothing.

## 9. API (planned; documented in `docs/api-v1.md` only when implemented)

| Method and path | Role | Purpose |
|---|---|---|
| `POST /forecast-previews` | viewer+ | **First slice.** Body `{store_id, product_ids (1..20), origin_date, horizon_days, as_of?, policy?, seed?, compare?: {origins, spacing}}`. Read-only computation, nothing stored (§8.4a). Returns outcomes for every requested product, forecasts, baseline comparison (evidence class A), explorer data, provenance, `content_sha256` |
| `POST /forecast-runs` | analyst, admin | Body `{client_request_id, store_id, product_ids, origin_date, horizon_days, as_of?, policy?, seed?}`. 201 new, 200 existing. 422 `invalid_horizon`, `origin_not_completed`, `invalid_product_list`, `invalid_as_of`; 404 store or product; 409 retryable `transaction_conflict` |
| `GET /forecast-runs` | viewer+ | List with cursor, filters `store_id`, `origin_date` |
| `GET /forecast-runs/{id}` | viewer+ | Run header, config, provenance, counts, status |
| `GET /forecast-runs/{id}/series` | viewer+ | Outcomes per (product, role); filters `outcome`, `reason_code`, `product_id` |
| `GET /forecast-series/{id}` | viewer+ | Full forecast: points, windows, flags, fallback chain, data summary |
| `GET /forecasts/latest` | viewer+ | `store_id`, `product_id`: the latest produced primary and baseline |
| `GET /forecast-series/{id}/explorer` | viewer+ | History plus forecast plus baseline plus scores (§10) |
| `POST /forecast-runs/{id}/verify` | analyst, admin | Replay check, writes nothing |
| `POST /backtests` | analyst, admin | Spec in §6.1. Synchronous, capped |
| `GET /backtests/{id}`, `/metrics`, `/points` | viewer+ | Results; metrics filtered by group |
| `POST /forecast-series/{id}/scores` | analyst, admin | Live scoring at `scored_as_of` (default: latest) |
| `GET /forecast-series/{id}/scores` | viewer+ | Live scores |

Errors are RFC 9457 with stable codes. Request models use `extra="forbid"`.
Decimals are JSON strings. No endpoint mutates a stored forecast.

## 10. Forecast Explorer contract (UI is a later task)

### 10.1 Payload (`/forecast-series/{id}/explorer?history_days=120`)

```json
{
  "forecast_id": "…", "run_id": "…", "data_origin": "live|demonstration",
  "store": {"id":"…","code":"…","timezone":"Africa/Lagos"},
  "product": {"id":"…","sku":"…","name":"…","base_unit":"each","is_discrete":true},
  "origin_date": "2026-03-01", "as_of": "…", "horizon_days": 14,
  "model": {"id":"negbin","version":"1","policy":"rule_v1","requested":"negbin","fallback_used":false,
            "params_validated": false},
  "value_kind": "estimated",
  "history": [{"date":"2026-02-28","status":"observed|observed_zero|missing",
               "quantity_base_qty":"12","value_kind":"observed|derived|null",
               "censoring":"possibly_censored|no_stockout_observed|no_inventory_evidence"}],
  "forecast": [{"target_date":"…","h":1,"median_base_qty":"11","mean_base_qty":"11.4",
                "quantiles":{"0.01":"2","0.05":"4","0.10":"5","0.25":"8","0.50":"11",
                             "0.75":"14","0.90":"18","0.95":"20","0.99":"26"}}],
  "windows": [{"days":7,"mean_base_qty":"80.1","quantiles":{…},"method":"mc_cumulative_samples","mc_paths":10000}],
  "baseline": {"model":{…}, "forecast":[…]},
  "data_quality": {"class":"smooth","n_usable":150,"n_missing":20,"n_censored_excluded":6,
                   "share_no_inventory_evidence":0.83,"zeros_from_coverage_share":0.12,
                   "leading_days_masked":0,"exposure_basis":"all_history","flags":["censored_days_excluded"]},
  "limitations": [{"code":"stockouts_undetectable","text":"…"}],
  "track_record": {"backtests":[{"id":"…","skill_vs_baseline":null}], "live_scores":{"n":0}}
}
```

`limitations[].text` is composed by the server from a fixed catalogue keyed by flag
code (like the ingestion issue catalogue), so UI wording is tested once.

### 10.2 Display rules (verified by tests)

- Actuals: `observed` solid points, `observed_zero` hollow marker with a note when
  it came from a coverage claim, `missing` is a **gap** (never a zero, never
  interpolated), `possibly_censored` a distinct marker and excluded-from-training
  label.
- Forecast: median line, bands for 50, 80, 90, 98% shaded from the quantiles. The
  98% band is drawn only if `tail_levels_extrapolated` is absent or labelled.
  Every number shown (table, tooltip, label) appears with its interval and the
  "estimated" label. No bare point forecast anywhere.
- Discrete products: integer axis ticks; continuous: decimal formatting by unit.
- Controls: store, SKU search (existing product search), horizon (1..H) and
  window (1-day, k-day cumulative), origin picker (stored runs only), baseline
  overlay toggle, history length.
- Model panel: model id and version, policy, fallback chain, params,
  "parameters not validated by backtest" when `params_validated` is false.
- Data-quality panel: counts above, flags with plain-language text, link to the
  Data Quality page for the same store and product.
- Track record: "No backtest evidence for this model on this data" when there is
  none, else skill vs baseline with its interval, coverage table, and the L-E1
  notice. No composite confidence score.
- Demonstration data: the existing banner and badge; any metric on synthetic data is
  labelled synthetic.
- Not-produced series show the reason and the data summary, never a blank chart or
  a zero line.

### 10.3 Frontend tests

Vitest: every rendered quantity has an interval and an `estimated` label; missing
renders as a gap; not-produced renders reason; no-evidence message appears when
`track_record` is empty. Playwright: seed, run a forecast through the API, open the
Explorer, check the above against the real backend. Generated API types are
regenerated from OpenAPI (existing mechanism).

### 10.4 States the payload must carry

- **Not produced**: `{"outcome":"not_produced","reason_code":"censored_history",
  "reason_detail":{...},"contributing_conditions":[...],"data_summary":{...},
  "forecast":null}`. The UI shows the reason text and the data summary, never an
  empty chart or a zero line.
- **Preview**: `"persisted": false`, `"content_sha256"`, and a visible "not stored"
  label.
- **Comparison block**: `{"evidence_class":"A_statistical_rolling_origin",
  "optimistic": true, "origins": 8, "models": [{"model":"seasonal_naive",
  "mean_pinball":"...","wape":null,"wape_null_reason":"zero_actuals",
  "skill_vs_baseline":"...","interval":[...],"n_targets":112,"n_missing_excluded":9,
  "n_censored":4}]}`. It is always labelled with its evidence class and the optimism
  notice. No composite score.
- **Degraded**: `degraded: true` shows every `degraded` flag with its text.

## 11. Testing strategy

Principle: each test targets a way the system could be wrong, and a fault-injection
suite proves the tests can fail.

### 11.1 Unit

| Target | Failure mode caught |
|---|---|
| Quantile helpers: ties, `p` at 0.01 and 0.99, single-point samples, weights with float noise | Off-by-one at CDF boundaries; `ceil(np)` errors |
| `build_series`: state assignment and precedence, exposure masking, absent or duplicate date raises, gate ladder (one case per gate and per overlap), class boundaries at ADI 1.32 and CV² 0.49 exactly | Missing treated as zero; compressed axis; misordered gates; boundary misclassification |
| Eligibility matrix, table-driven: one case per cell and per reason code | An ineligible model running |
| Policy and fallback: chain recorded, `fallback_used` iff `used != requested` | Silent substitution |
| Metrics: WAPE with `sum y = 0`, MASE scale 0, pairs < 14, pinball hand-computed cases, Wilson interval known values, bootstrap with fixed seed golden | Division by zero returned as 0 or inf; metrics that cannot fail |
| Hash golden values (`fcast-input-v1`, output hash, config hash) | Silent format change breaking replay |
| `SplitMix64` golden vector; `spawn` distinct and stable; uniforms in the open interval | Platform-dependent streams; 0 or 1 draws |
| Decimal to float to Decimal quantization keeps order | Rounding that breaks monotonicity |

### 11.2 Property-based (Hypothesis; `derandomize=True` in CI)

Generators build series with arbitrary masks, runs of zeros, single positives,
huge values, all-zero, constant series, and weekday patterns.

- Every model that is eligible returns a valid result: quantiles ordered,
  nonnegative, finite, integer for discrete, mean consistent with the
  distribution (I-F2, I-F3, I-F9, I-F13).
- **Representation equivalence** (I-F7): the dense series (a slot per date plus a
  state array) and the sparse series (window bounds plus dated usable values)
  produce bitwise-equal output for every model.
- **Calendar translation invariance** (I-F7): shifting every date (history, origin,
  targets) by any integer number of days leaves all quantiles unchanged. A shift that
  is not a multiple of 7 relabels weekdays; output is still identical because no
  weekday is special.
- **Alignment**: target date of horizon step `h` is `origin + h` whatever the gaps;
  the output rows' dates equal the expected dates.
- **Lag semantics**: `lag_pairs(l)` equals a brute-force enumeration of date pairs
  `(d, d + l)` with both usable, on series with arbitrary gaps.
- **Masked-value irrelevance**: changing the raw quantity on a masked date (missing,
  censored, pre-exposure) cannot change output.
- **Axis-compression negative control**: a reference implementation that drops
  masked dates and renumbers positions gives *different* output on gapped series
  with a weekday pattern; the equivalence tests must reject it (kept as a fault,
  §11.7).
- **Censored-day invariance**: changing the quantity on a `possibly_censored` day
  leaves output bitwise unchanged (I-F8).
- **Order invariance**: shuffling the order of series in a run, or removing other
  series, does not change a series' output (I-F12).
- **Window consistency**: window mean = sum of daily means; `k = 1` window equals
  the day marginal; NB closed form vs simulation within a Monte Carlo tolerance
  (I-F10).
- **Quantile function**: for NB, `F(Q(p)) >= p` and `F(Q(p) - 1) < p` (the ppf is
  verified, not trusted).
- **Seed behaviour**: same seed same output; different seeds change only
  Monte-Carlo-derived fields (`tsb_empirical` windows), never daily marginals
  (I-F4, I-F12).
- Missing is not zero: replacing a missing day by an observed zero changes the
  input hash and, where the day is inside the model's information, the output.
- **Window monotonicity and prefix stability** (I-F19): window quantiles are
  nondecreasing in `k`, and changing `H` does not change windows for `k <= min(H)`.
- **Taxonomy** (I-F21): every series maps to exactly one reason by the precedence
  table; `contributing_conditions` is a superset containing it; `not_produced` rows
  have no points.
- **Completeness** (I-F18): the set of primary results equals the requested set for
  random requests that mix every outcome.
- Metrics: pinball `>= 0`; zero for exact forecasts; coverage in [0, 1]; strata
  partition every target (I-E2, I-E10).

### 11.3 Temporal leakage (I-F1, I-E1, I-E5)

Three layers, because leakage can hide at each:

1. **Pure**: given a full series, `build_series(prefix up to t)` is called with
   every later value perturbed (including masked to observed, observed to missing,
   censoring flag toggled); forecast output is bitwise equal.
2. **Preparation (database)**: import a base batch, record `K`, import a later
   batch with sales on dates `<= t` (late arrival, `recorded_at > K`) and a coverage
   claim, and a retraction. A run at `(t, K)` is bitwise equal before and after
   (knowledge-time leakage; I-D11 in the forecasting path).
3. **Backtest**: for each fold, perturb all data after `t_k`; fold forecasts are
   unchanged; fold targets are strictly after training; folds are ordered.

### 11.4 Missing versus zero, exposure, stockouts

- **Exposure** (I-F20): a product whose first positive sale lies before the window is
  never masked; one whose first sale is inside the window has its covered zeros before
  it masked and `leading_days_masked` equal to their count; missing days before it
  stay `masked_missing`; a product with no evidence reaches `no_demand_observed`;
  `window_only` evidence sets `exposure_window_only`; `keep` vs `mask` change the
  output in the expected direction on a constructed fixture; `Product.created_at` is
  never read (a test fails if it is passed in).

- Series with a 10-day gap (no coverage): gap masked; forecast differs from the same
  series with the gap covered as zeros; `n_missing` and usable counts correct.
- A coverage claim creating `observed_zero` is flagged in `zeros_from_coverage_share`.
- Seeded stockouts (zero-on-hand snapshots): days excluded; counts match; level
  estimate higher than with censored zeros included (recovery test with known
  demand); `no_inventory_evidence` majority raises `stockouts_undetectable`.
- Evaluation: censored actuals reported separately, never in headline; missing
  actuals excluded and counted.

### 11.5 Deterministic replay and preview equivalence

A preview repeated with the same `as_of` returns the same `content_sha256`; a persisted
run of the same request carries the same value (I-F22).

Same request twice (explicit `as_of`, seed) gives equal `run_sha256` and equal row
bytes. `verify` returns `match`. After unrelated later imports, `verify` still
returns `match`. A changed platform fingerprint (simulated) returns
`match_within_tolerance` at six places.

### 11.6 Statistical recovery (synthetic only, seeded)

- Generate NB series with known `mu`, `phi`, weekday pattern; fit; compare hit rates
  at the grid to nominal inside tolerances derived from binomial standard errors
  (stated in the test comment). A Poisson-collapse control: on overdispersed data
  the predictive variance must be at least the sample variance within tolerance.
- **`negbin` derivation checks (mathematical, not only algebraic).**
  V1 *Exact conjugacy*: with unit weights and a proper prior, the BetaNB pmf equals
  brute-force numerical integration of `NB(r, p) x Beta(a, b)` over `p` (to 1e-10)
  on a grid of `(r, a, b)`.
  V2 *Moments*: the `E` and `Var` formulas equal sums over the pmf; the window
  oracle of §5.4 equals a large simulation of the stated mechanism.
  V3 *Recurrence*: the log-pmf recurrence equals the direct `gammaln` expression.
  V4 *Limit*: BetaNB with `r = 1e6` matches the Gamma–Poisson NB (the two
  branches agree at the switch).
  V5 *Simulation-based calibration* (Talts et al.): draw `p` from a proper prior,
  simulate data, compute the posterior; rank statistics of the true `p` are uniform
  (chi-square, fixed seeds). This checks the Bayesian computation, which algebra
  alone cannot.
  V6 *Frequentist coverage under the stated process*: with exponential weights and
  tempering, hit rates at each grid level over many stationary synthetic series are
  within binomial tolerance of nominal. This tests the tempering approximation. A
  level-shift negative control must show the expected under-coverage (documented,
  not hidden).
  V7 *Estimator study*: bias and spread of `phi_hat` over a grid of `(m, phi, n)`,
  written to a report; the dispersion estimator is known to be biased at low `m`.
  V8 *Contingency*: if V5 or V6 fails beyond tolerance, ship Plan B (plug-in NB with
  `parameter_uncertainty_ignored`) and record why. No unproved term is added to rescue
  the model.
- **`tsb_empirical` checks.** Daily marginals: for fixed `(p, G)`, the mixture
  quantile equals the weighted type-1 quantile; `E` and `Var` formulas equal sums.
  Occurrence: with no gaps and negligible prior, `p_tilde` matches the TSB recursion
  within the prior's effect; with gaps, weights follow calendar distance (a test
  inserts masked days and checks `S1 + S0`). Windows: with fixed sizes the
  BetaBinomial oracle for `E` and `Var`; with size uncertainty the mean is unchanged
  and the variance is larger. Sensitivity report over `alpha`, `beta`, prior.
- **Power controls for the evaluation harness**: (a) a deliberately too-narrow
  forecaster must be flagged under-covering; (b) a model compared with itself must
  give `skill = 0` exactly; (c) a clearly better oracle must give `skill > 0` with
  an interval excluding 0; (d) on pure noise two different models must not show
  significant skill more often than the stated rate across many seeds. These guard
  against a harness that always says "good".
- No test asserts accuracy against invented "expected" numbers.

### 11.7 Fault injection (tests of the tests)

`tests/property/test_fault_injection.py` monkeypatches known bugs into the
pipeline (leak one future day; treat missing as zero; include censored days;
**compress the time axis by dropping masked dates and renumbering**; shift the
weekday after a gap; keep pre-exposure zeros while claiming to mask them; sort
quantiles incorrectly; round discrete quantiles; drop the baseline; use mean of
ratios for WAPE; compute a window quantile as the sum of daily quantiles; reuse the
same uniform for every day of a window; silently omit a not-produced product; label
a class A backtest as class B) and asserts that
at least one named invariant test fails for each. A fault that survives means a
missing test.

### 11.8 Integration (real PostgreSQL 16)

Migrations upgrade and downgrade; app role cannot UPDATE or DELETE forecast rows;
CHECK constraints reject non-monotone, negative, non-integer-for-discrete rows
inserted directly; RLS cross-tenant read returns nothing; `client_request_id`
idempotency including a concurrent double submit; atomicity (injected failure
mid-write leaves no rows); concurrent ingestion commit during a run; demonstration
tenant propagation of `data_origin`; the `/explorer` payload against seeded demo
data; coverage-batch-id provenance in `input_batch_ids`.

### 11.9 Performance (opt-in `make measure-forecasting`, prints `MEASURE` lines)

Scenarios: 100 products x W = 366 x H = 28 end-to-end; NB quantiles at `mu = 1e5`;
windows at `N = 10,000` paths for `negbin` and `tsb_empirical`; a backtest of 100 series x 26 origins x 3 models;
database write of the largest run; memory high-water mark; scaling check for a
quadratic regression (time at n and 2n). Limits and any timeouts are set from these
numbers after measurement, as ingestion limits were, not before.

### 11.10 Acceptance (HTTP, end to end)

Seed demo tenant, create run, fetch explorer payload, verify replay, run a small
backtest, score a stored forecast after importing later actuals, check that the
forecast rows are byte-unchanged afterwards.

## 12. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| No real data; defaults are guesses (D-F1) | Intervals mis-calibrated | Label unvalidated; harness before models; class C scoring; policy changes need a backtest id |
| Class A optimism (L-E1) and class B needs progressive uploads | Overstated performance; B often impossible | Evidence class on every result; refuse B when unreconstructable; claims matrix; forward scoring |
| SKU age and availability unknown (D-F2, D-F17) | Rate biased up (`mask`) or down (`keep`) for slow or new SKUs | Exposure rule with explicit flags; policy compared in backtests; optional catalog `listed_from` decision |
| Unflagged stockouts depress sales | Under-forecast of demand | `stockouts_undetectable`; strata; future inventory-based work |
| `negbin` assumes stationarity and independence | Intervals too narrow at long horizons or after level shifts | Horizon-bucket calibration; level-shift negative control; Plan B; no drift term without evidence |
| `negbin` derivation relies on a tempering heuristic and a plug-in `phi` | Miscalibration | Verification V1 to V8 gate; Plan B |
| TSB sizes limited to observed values; occurrence prior matters at short history | Narrow upper tail; prior influence about 9% at 14 days | `size_support_limited`; sensitivity report |
| Windows share one random stream design | A bug couples days or horizons | Prefix-stability and monotonicity tests; fault injection |
| Windows are Monte Carlo (`N = 10,000`) | Tail noise | Tail-count rule; `mc_paths` stored; error stated |
| Cross-SKU dependence unspecified | Portfolio risk understated by independence | Stated in §5.4; the later simulation spec must define it |
| Preview is not stored | Cannot cite a preview later | Content hash; deterministic recomputation; persistence milestone |
| Ingestion row limit (D-F7) | Few products have deep history | Report usable-day counts; product decision |
| Library numerics (`scipy`) | Wrong quantiles at boundaries | Verified quantiles; CDF-definition property tests |
| Synchronous run time | Timeouts | Measure; cap; background jobs next |
| Scope creep to ETS and ML | Delay without evidence | Entry gate in §1.2 |
| Forecast row volume | Storage growth | Measure; retention decision (D-F8) |
| Misuse of forecasts as orders | Advisory boundary | No outbound code; downstream treats `not_produced` as unknown demand |
