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
