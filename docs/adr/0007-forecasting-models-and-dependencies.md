# ADR 0007: Initial forecasting models and numerical dependencies

Status: proposed (task 05 specification; not implemented)

## Context
`architecture.md` lists "StatsForecast or statsmodels; the choice follows an
evaluation spec". No real data exists, so no model has evidence.

## Decision
- **Ship five pure models:** `seasonal_naive` (baseline), `historical_mean`,
  `naive` (comparator), `negbin`, `tsb_empirical`.
- **Do not ship ETS, Croston, or SBA** in v1 (reasons in design §1.1, §1.2). ETS has
  an explicit evidence gate. Croston and SBA are mean-only methods without a
  distribution; TSB covers their use case.
- **`negbin` is not a pure conjugate Poisson-Gamma predictive** because that collapses
  to Poisson as history grows (design §1.3). It carries an estimated dispersion and
  an explicit level-uncertainty term.
- **Dependencies: add `numpy` and `scipy`; do not add `pandas`, `statsmodels`,
  `statsforecast`, or `numba`.** scipy is used for the negative binomial CDF and
  quantile (`scipy.stats.nbinom`) and the incomplete beta inverse. numpy is used for
  array kernels. Both have wheels for Python 3.12 and are already named in the stack.
  Quantiles from scipy are verified against the CDF definition in code and tests.
  `mypy --strict` may need a stubs package as a dev dependency.
- **Randomness:** an in-repo SplitMix64 `RandomSource` with keyed `spawn`, and
  inverse-transform sampling only. Not `numpy.random.Generator` (method streams are
  not guaranteed stable across versions) and not `random.Random`.
- **Determinism claim:** bitwise on one platform fingerprint (Python, numpy, scipy,
  architecture); tolerance across fingerprints. Fingerprint stored with each run.

## Alternatives rejected
- *statsmodels ETS:* no clean handling of masked days; Gaussian support; heavy
  dependency tree.
- *StatsForecast:* numba JIT, long cold start, harder determinism; fast, but speed is
  not yet a measured need.
- *Pure Python with no numeric dependency:* feasible for small runs. Rejected for the
  NB quantile and for backtest cost, but it remains the fallback if scipy causes
  trouble, since the NB CDF is a short recurrence.

## Consequences
- Two new runtime dependencies in `uv.lock`, covered by the supply-chain rule
  (reasons stated here).
- Any later model library needs its own ADR and the evidence gate.

## Addendum, revision 2 (refinement pass)

- **Dependency timing.** The first slice (baselines, preview, quick evaluation) adds
  **no** third-party dependency: empirical quantiles and a scalar counter-based stream
  need only the standard library. numpy and scipy are added with the probabilistic
  models (task 13), with the same reasons as above.
- **`negbin` is a Beta–negative-binomial posterior predictive** of a Gamma–Poisson
  hierarchy: weighted Poisson pseudo-ML level, moment estimator of the dispersion with a
  leverage correction, a Jeffreys-type prior, per-weekday groups, a heavy-tail guard
  (`a > 3`), and a Gamma–Poisson limit. The earlier moment-matched level term and the
  shrinkage constants are removed because they had no derivation, and a mean-shift term
  was missing from the approximation. A derivation and eight verification checks are in
  design §4.4.4 and §11.6. **Plan B**, a plug-in NB flagged
  `parameter_uncertainty_ignored`, ships if verification fails.
- **`tsb_empirical` is a full predictive distribution**: calendar-time discounted
  Beta–Bernoulli occurrence (no initial state), event-time discounted empirical sizes,
  Dirichlet size uncertainty in windows. It is not TSB's point forecast.
- **Windows come from cumulative samples** of each model's joint predictive
  (`N = 10,000`), never from daily quantiles and never from a moment-matched closed
  form. Closed forms are test oracles.
- **Streams are counter-based** (stateless, addressed by `(key path, index)`). The
  sequential generator of the first draft is replaced: counters give order independence,
  vectorization, and horizon-prefix stability.
- **`tsb_empirical` `alpha` is 0.05, not 0.1**; all smoothing constants remain
  placeholders until a pre-registered backtest (D-F1).

## Addendum, task 13 (dependencies added)

- **Added:** `numpy>=2.2,<3` (locked 2.5.5) and `scipy>=1.15,<2` (locked 1.18.1) as
  runtime dependencies; `scipy-stubs>=1.18.1.1,<1.19` as a development dependency so
  `mypy --strict` checks calls into scipy. Nothing else was added.
- **Why each is needed:** scipy provides `gammaln` and `betaln` for the negative binomial
  log-pmfs and `betaincinv` / `gammaincinv` / `nbinom.ppf` for inverse-transform sampling
  of windows (task 16), and its quadrature is the independent reference in check V1.
  numpy provides the vectorised `uint64` stream that 10,000-path windows need (task 16)
  and the chunked CDF tables.
- **Where they are used:** `forecasting/domain/families.py` (scipy.special, numpy) and
  `core/random_np.py` (numpy). `core/random.py` stays standard-library only. The domain
  purity test still forbids `numpy.random`; no library sampler is used.
- **Precision:** the count families' CDFs are float64 sums with a stated quantile tolerance
  of `1e-12`, so their `cdf` and `mean_exact` return the exact value of a float result as a
  `Fraction`, not an exact rational. `Empirical` and `ZeroInflatedEmpirical` stay exact.
  Specs store floats as `float.hex` strings, which round-trip exactly.
- **Verification run in CI:** V1 (pmf equals the integrated NB x Beta mixture to 1e-10 on a
  27-point grid), V2 (moments equal pmf sums; the window oracle equals a seeded
  simulation within 4 standard errors), V3 (recurrence equals the direct expression),
  V4 (BetaNB at `r = 1e6` equals the Gamma-Poisson branch to 1e-5 in CDF), the
  CDF-definition properties for every family, and the vector stream equal to the scalar
  stream bit for bit. The run metadata already records numpy and scipy versions in the
  platform fingerprint.

## Addendum, task 14 (`negbin` decision gate)

- **Decision: ship the Beta-NB posterior predictive** (`negbin_variant = "posterior"`, the
  default). Plan B (`"plugin"`) stays available as a config variant and is not used by any
  policy. Evidence, all synthetic (`docs/reports/negbin-verification-synthetic.md`,
  `make report-negbin`):
  - V5 (simulation-based calibration of the level posterior): chi-square p-values 0.97,
    0.06 and 0.76 on three prior and data settings, 4,000 simulations each.
  - V6 (next-day coverage under the stated process, 1,500 series per cell): every one of 18
    cells (mean 0.7, 3, 15; dispersion 0.1, 0.6, 1.5; flat or weekly pattern) has all seven
    hit rates within 4 binomial standard errors; worst z = +3.4.
  - Plan B under-covers the 95% level in 6 of 9 cells (z down to -5.3), as expected from
    ignoring level uncertainty.
- **Known limits, documented rather than corrected:** at dispersion 1.5 the dispersion
  estimate is 14-22% low and the lower levels are slightly over-hit (intervals a little
  narrow), within tolerance. A level that doubles over the last 14 days gives large
  under-coverage (z down to -32.5): stationarity (A2) is an assumption.
- **No term was added to rescue the model.**


## Addendum, task 17 (policy checkpoint)

- **Decision (human, at the task 17 checkpoint): revise `rule_v1`.** Evidence: the synthetic
  benchmark `docs/reports/oracle-benchmark-synthetic.md` (code `e09a45b`, seed 17).
  - Baseline: `historical_mean`, or `naive` when `historical_mean` is the primary. It was
    `seasonal_naive`, which was worse than `historical_mean` in most regimes.
  - Primary `negbin` only for discrete products of series class **smooth**. It was smooth and
    erratic. On erratic, `negbin` and `historical_mean` were indistinguishable (loss / oracle
    1.07 against 1.08, skill interval containing 0); multi-day windows alone are not a reason
    to select a model. This is conservative, not a finding that `negbin` cannot model erratic
    demand; revisit with real evidence.
  - `tsb_empirical` is no longer a primary candidate. On intermittent and lumpy series it was
    no better than `historical_mean`, and its 98% interval under-covered in 8 of 10 regimes
    (a single day cannot exceed the largest size seen). It stays a comparator. Consequence:
    intermittent and lumpy products have no multi-day windows; later inventory simulation
    needs a joint model for slow movers (open).
  - Closed weekdays: no closure is inferred; `negbin` fails with `degenerate_level` and the
    series falls back to `historical_mean`, recorded.
  - Previews compute no windows until task 24 (`deferred_performance`); the limit stays 20.
- **Timing:** recorded now, activated after persistence (tasks 18 to 20) as task 20a.
  `slice_v0` remains the production policy until then. *Activated 2026-12-05 (task 20a).*
  Stored runs, like previews, compute no windows until task 24, so that a run equals its
  preview (I-F22). Runs stored under `slice_v0` replay with their own stored policy.
- **Requirement on persistence:** it must not be designed around `slice_v0`. Stored runs keep
  policy identity, version and definition, every candidate's status and reasons, the
  distinction between insufficient evidence, ineligibility and fit failure, model config and
  provenance, and why windows are absent.
- **Evidence limits:** synthetic data only; five of ten regimes come from the family `negbin`
  assumes. `params_default_unvalidated` stays until the evidence gate (task 25).
