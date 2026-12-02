"""SYNTHETIC benchmark of the five forecast models (oracle-forecasting task 17; design 11.6).

Every series is generated here from a stated process with a fixed seed; none is real. Each
process also gives the TRUE daily demand distribution, so every model is also scored against
an oracle that forecasts with the true distribution (design 11.6: the true quantiles minimise
expected pinball loss, I-E8). The benchmark shows whether the models behave as derived and
where they break. It is not evidence of accuracy on real retail sales, and it does not select
a policy: that is a human decision (tasks.md, task 17 checkpoint).

All models run through the class A harness (``evaluate_series``) exactly as backtests do, with
the five models side by side. Nothing here changes the production policy (``slice_v0``).
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

import numpy as np
from scipy import stats
from scipy.special import ndtri

from memreda.core.canonical import canonical_json
from memreda.core.random import CounterRandom, RandomSource
from memreda.core.random_np import uniform_array
from memreda.evaluation.api import (
    MetricBlock,
    RollingResult,
    ScoredTarget,
    compare_models,
    evaluate_series,
    group_report,
)
from memreda.evaluation.domain.metrics import mean_pinball, pinball
from memreda.evaluation.domain.strata import Stratum
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.models.registry import default_registry
from memreda.forecasting.domain.quantiles import LEVELS
from tests.fixtures.synthetic.forecasting import ORIGIN, days_from_tokens

SYNTHETIC = True
MODELS = ("seasonal_naive", "historical_mean", "naive", "negbin", "tsb_empirical")
WEEK = (1.0, 1.1, 0.9, 0.9, 1.2, 1.5, 0.4)  # Monday..Sunday multipliers, invented
HORIZON = 14
N_ORIGINS = 8
SPACING = 7
WINDOW = 182
DAYS = WINDOW + SPACING * (N_ORIGINS - 1) + HORIZON  # every fold has a full window
LAST = ORIGIN  # the last generated day; the last origin is HORIZON days earlier
FIRST = LAST - timedelta(days=DAYS - 1)
LAST_ORIGIN = LAST - timedelta(days=HORIZON)
ORIGINS = [LAST_ORIGIN - timedelta(days=SPACING * k) for k in range(N_ORIGINS - 1, -1, -1)]


class Truth:
    """The true daily demand distribution of one day (a pmf on whole units)."""

    def quantile(self, level: Fraction) -> int:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class NB(Truth):
    mean: float
    phi: float

    def quantile(self, level: Fraction) -> int:
        if self.mean <= 0:
            return 0
        r = 1.0 / self.phi
        p = r / (r + self.mean)
        top = int(stats.nbinom.ppf(min(float(level) + 1e-9, 1 - 1e-12), r, p)) + 2
        cdf = stats.nbinom.cdf(np.arange(top + 1), r, p)
        return int(np.argmax(cdf >= float(level) - 1e-12))


@dataclass(frozen=True, slots=True)
class ZeroInflated(Truth):
    """``P(0) = 1 - p``; otherwise a size from ``sizes`` (value -> probability), exact."""

    p: Fraction
    sizes: tuple[tuple[int, Fraction], ...]

    def quantile(self, level: Fraction) -> int:
        cum = 1 - self.p
        if level <= cum:
            return 0
        for value, prob in self.sizes:
            cum += self.p * prob
            if cum >= level:
                return value
        return self.sizes[-1][0]


@dataclass(frozen=True, slots=True)
class Poisson(Truth):
    mean: float

    def quantile(self, level: Fraction) -> int:
        top = int(stats.poisson.ppf(min(float(level) + 1e-9, 1 - 1e-12), self.mean)) + 2
        cdf = stats.poisson.cdf(np.arange(top + 1), self.mean)
        return int(np.argmax(cdf >= float(level) - 1e-12))


ZERO = ZeroInflated(Fraction(0), ((1, Fraction(1)),))  # a known zero (closed day)

Tokens = list[Any]
Generated = tuple[Tokens, list[Truth]]


def dates() -> list[date]:
    return [FIRST + timedelta(days=i) for i in range(DAYS)]


def nb_draws(means: list[float], phi: float, stream: RandomSource) -> list[int]:
    r = 1.0 / phi
    m = np.array(means)
    y = stats.nbinom.ppf(uniform_array(stream, 0, len(means)), r, r / (r + np.maximum(m, 1e-12)))
    return [0 if mu <= 0 else int(v) for mu, v in zip(means, y, strict=True)]


def weekly(level: float, day: date) -> float:
    return level * WEEK[day.weekday()]


def nb_regime(level: Callable[[date], float], phi: float) -> Callable[[RandomSource], Generated]:
    def generate(stream: RandomSource) -> Generated:
        means = [level(d) for d in dates()]
        return list(nb_draws(means, phi, stream)), [NB(m, phi) for m in means]

    return generate


def pick_size(sizes: tuple[tuple[int, Fraction], ...], u: float) -> int:
    """Inverse transform over the size pmf."""
    cum = 0.0
    for value, prob in sizes:
        cum += float(prob)
        if u < cum:
            return value
    return sizes[-1][0]


def zi_regime(
    p: Fraction, sizes: tuple[tuple[int, Fraction], ...]
) -> Callable[[RandomSource], Generated]:
    truth = ZeroInflated(p, sizes)

    def generate(stream: RandomSource) -> Generated:
        u = uniform_array(stream, 0, DAYS)
        v = uniform_array(stream.spawn("size"), 0, DAYS)
        tokens: Tokens = []
        for a, b in zip(u, v, strict=True):
            if a >= float(p):
                tokens.append("z")  # a claimed zero: the day is fully reported
                continue
            tokens.append(pick_size(sizes, b))
        return tokens, [truth] * DAYS

    return generate


SHIFT_DATE = LAST_ORIGIN - timedelta(days=28)  # the level doubles from here
LAUNCH = ORIGINS[0] - timedelta(days=21)  # new SKU: first possible sale


def censored(
    base: Callable[[RandomSource], Generated], share: float
) -> Callable[[RandomSource], Generated]:
    """On a share of days a stock count shows zero on hand and sales are capped at half the
    demand: the recorded sales understate demand there (design 3.5)."""

    def generate(stream: RandomSource) -> Generated:
        tokens, truth = base(stream)
        u = uniform_array(stream.spawn("stockout"), 0, DAYS)
        return [("c", t // 2) if a < share else t for t, a in zip(tokens, u, strict=True)], truth

    return generate


def gappy(
    base: Callable[[RandomSource], Generated], share: float
) -> Callable[[RandomSource], Generated]:
    """In a share of weeks, three days are missing (no row, no coverage claim)."""

    def generate(stream: RandomSource) -> Generated:
        tokens, truth = base(stream)
        u = uniform_array(stream.spawn("gap"), 0, DAYS // 7 + 1)
        return [
            "m" if u[i // 7] < share and 1 <= i % 7 <= 3 else t for i, t in enumerate(tokens)
        ], truth

    return generate


def new_sku(stream: RandomSource) -> Generated:
    tokens, truth = nb_regime(lambda d: weekly(4.0, d), 0.3)(stream)
    for i, d in enumerate(dates()):
        if d < LAUNCH:
            tokens[i], truth[i] = "z", ZERO  # claimed zeros before the product was on sale
    return tokens, truth


def closed_sundays(stream: RandomSource) -> Generated:
    tokens, truth = nb_regime(lambda d: weekly(8.0, d), 0.1)(stream)
    for i, d in enumerate(dates()):
        if d.weekday() == 6:
            tokens[i], truth[i] = "z", ZERO  # closed: claimed zero, true demand zero
    return tokens, truth


def serially_correlated(stream: RandomSource) -> Generated:
    """Outside every model's assumptions: a latent log-level AR(1), rho 0.8, innovation sd 0.3
    (stationary sd 0.5), times the weekly pattern; Poisson counts given the level. The truth is
    Poisson(level of that day): an oracle that knows the latent level, which no forecaster can."""
    z = ndtri(uniform_array(stream.spawn("ar"), 0, DAYS))
    x = np.empty(DAYS)
    x[0] = 0.5 * z[0]
    for i in range(1, DAYS):
        x[i] = 0.8 * x[i - 1] + 0.3 * z[i]
    means = [weekly(8.0, d) * float(np.exp(v - 0.125)) for d, v in zip(dates(), x, strict=True)]
    y = np.asarray(stats.poisson.ppf(uniform_array(stream, 0, DAYS), np.array(means)))
    return [int(v) for v in y], [Poisson(m) for m in means]


SMALL_SIZES = ((1, Fraction(1, 2)), (2, Fraction(3, 10)), (3, Fraction(1, 5)))
LUMPY_SIZES = (
    (1, Fraction(2, 5)), (2, Fraction(1, 5)), (5, Fraction(3, 20)), (10, Fraction(3, 20)),
    (30, Fraction(1, 10)),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Regime:
    name: str
    description: str
    generate: Callable[[RandomSource], Generated]


SMOOTH = nb_regime(lambda d: weekly(8.0, d), 0.1)
REGIMES = (
    Regime("smooth", "NB2, mean 8 x weekly pattern, phi 0.1", SMOOTH),
    Regime(
        "erratic", "NB2, mean 5 x weekly pattern, phi 1.0", nb_regime(lambda d: weekly(5.0, d), 1.0)
    ),
    Regime(
        "intermittent", "sale on 25% of days, sizes 1-3", zi_regime(Fraction(1, 4), SMALL_SIZES)
    ),
    Regime("lumpy", "sale on 12% of days, sizes 1-30", zi_regime(Fraction(3, 25), LUMPY_SIZES)),
    Regime(
        "level_shift",
        "smooth, then the level doubles 28 days before the last origin",
        nb_regime(lambda d: weekly(8.0 if d < SHIFT_DATE else 16.0, d), 0.1),
    ),
    Regime(
        "censored",
        "smooth; 10% of days stock out and record half the demand",
        censored(SMOOTH, 0.1),
    ),
    Regime("gappy", "smooth; in 25% of weeks three days are missing", gappy(SMOOTH, 0.25)),
    Regime(
        "new_sku", "claimed zeros until 21 days before the first origin, then NB2 mean 4", new_sku
    ),
    Regime(
        "serially_correlated",
        "Poisson with an AR(1) latent log-level (rho 0.8); outside every model's assumptions",
        serially_correlated,
    ),
    Regime(
        "closed_sundays",
        "smooth, but the store is closed on Sundays (claimed zeros)",
        closed_sundays,
    ),
)


class TimedModel:
    """Passes calls through to a model and records the wall time of each ``forecast``."""

    def __init__(self, model: Any, seconds: list[float]) -> None:
        self.model_id, self.version = model.model_id, model.version
        self._model, self._seconds = model, seconds

    def eligibility(self, *args: Any) -> Any:
        return self._model.eligibility(*args)

    def forecast(self, *args: Any) -> Any:
        start = time.perf_counter()
        try:
            return self._model.forecast(*args)
        finally:
            self._seconds.append(time.perf_counter() - start)


@dataclass(frozen=True, slots=True)
class RegimeRun:
    regime: Regime
    results: list[RollingResult]
    truth: dict[tuple[str, date], Truth]
    seconds: dict[str, list[float]]
    folds: int
    gate_rejected: dict[str, int]
    dataset_sha256: str  # SHA-256 over the canonical JSON of every series' day tokens
    datasets: dict[str, Tokens]


def run_regime(regime: Regime, *, n_series: int, seed: int) -> RegimeRun:
    seconds: dict[str, list[float]] = {m: [] for m in MODELS}
    base = default_registry()
    registry = {m: TimedModel(base[m], seconds[m]) for m in MODELS}
    root = CounterRandom(seed).spawn("benchmark", regime.name)
    results: list[RollingResult] = []
    truth: dict[tuple[str, date], Truth] = {}
    gate: dict[str, int] = {}
    datasets: dict[str, Tokens] = {}
    for i in range(n_series):
        key = f"{regime.name}-{i:03d}"
        tokens, truths = regime.generate(root.spawn("series", i))
        truth.update({(key, d): t for d, t in zip(dates(), truths, strict=True)})
        datasets[key] = tokens
        result = evaluate_series(
            days_from_tokens(tokens, LAST),
            series_key=key,
            base_unit="each",
            is_discrete=True,
            origins=ORIGINS,
            horizon=HORIZON,
            models=MODELS,
            registry=registry,  # type: ignore[arg-type]
            forecast_cfg=ForecastConfig(),
            model_cfg=ModelConfig(),
            rng=root.spawn("models", i),
        )
        for fold in result.folds:
            if fold.gate_reason is not None:
                gate[fold.gate_reason] = gate.get(fold.gate_reason, 0) + 1
        results.append(result)
    digest = hashlib.sha256(canonical_json([[k, v] for k, v in datasets.items()]).encode())
    return RegimeRun(
        regime, results, truth, seconds, n_series * N_ORIGINS, gate, digest.hexdigest(), datasets
    )


REFERENCE = "historical_mean"  # the comparison reference: the simplest model available everywhere
HEADLINE = {Stratum.UNCENSORED_CONFIRMED, Stratum.UNCENSORED_UNVERIFIED}


def oracle_loss(target: ScoredTarget, truth: Truth) -> Fraction:
    """Mean pinball loss of the true distribution's quantiles for this target's actual."""
    actual = target.actual
    if actual is None:
        raise ValueError("a missing actual is never scored (I-E3)")
    losses = [pinball(level, actual, Fraction(truth.quantile(level))) for level in LEVELS]
    return sum(losses, Fraction(0)) / len(losses)


def _value(metric: Any) -> float | None:
    return None if metric.value is None else float(metric.value)


def summarize(run: RegimeRun, *, n_resamples: int, seed: int) -> dict[str, Any]:
    by_model: dict[str, list[ScoredTarget]] = {m: [] for m in MODELS}
    unavailable: dict[str, dict[str, int]] = {m: {} for m in MODELS}
    for result in run.results:
        for target in result.targets:
            by_model[target.model_id].append(target)
        for model, reasons in result.unavailable.items():
            for reason, count in reasons.items():
                unavailable[model][reason] = unavailable[model].get(reason, 0) + count
    root = CounterRandom(seed).spawn("benchmark-compare", run.regime.name)
    out: dict[str, Any] = {}
    for model in MODELS:
        targets = by_model[model]
        report = group_report(targets)
        headline = [t for t in targets if t.stratum in HEADLINE]
        model_loss = sum((mean_pinball(t) for t in headline), Fraction(0))
        oracle = sum(
            (oracle_loss(t, run.truth[(t.series_key, t.target_date)]) for t in headline),
            Fraction(0),
        )
        block = report.headline
        times = sorted(run.seconds[model])
        entry: dict[str, Any] = {
            "folds_scored": run.folds
            - sum(unavailable[model].values())
            - sum(run.gate_rejected.values()),
            "folds": run.folds,
            "unavailable": dict(sorted(unavailable[model].items())),
            "counts": report.counts.as_dict(),
            "loss_vs_oracle": None if oracle == 0 else float(model_loss / oracle),
            "mean_pinball": None if not headline else float(model_loss / len(headline)),
            "oracle_mean_pinball": None if not headline else float(oracle / len(headline)),
            "ms_per_forecast_median": None if not times else 1000 * times[len(times) // 2],
            "ms_per_forecast_p95": None
            if not times
            else 1000 * times[int(0.95 * (len(times) - 1))],
        }
        if isinstance(block, MetricBlock):
            entry |= {
                "mae": _value(block.mae),
                "wape": _value(block.wape),
                "bias": _value(block.bias),
                "calibration": [
                    {
                        "interval": c.nominal,
                        "rate": round(c.hits / c.n, 4),
                        "n": c.n,
                        "verdict": c.verdict,
                    }
                    for c in block.calibration
                ],
            }
        else:
            entry["withheld"] = block.as_dict()
        if model != REFERENCE:
            entry["vs_" + REFERENCE] = compare_models(
                targets,
                by_model[REFERENCE],
                model_id=model,
                baseline_id=REFERENCE,
                horizon=HORIZON,
                spacing=SPACING,
                rng=root.spawn(model),
                n_resamples=n_resamples,
            ).as_dict()
        out[model] = entry
    return {
        "regime": run.regime.name,
        "description": run.regime.description,
        "series": len(run.results),
        "folds_per_model": run.folds,
        "folds_rejected_by_data_gate": dict(sorted(run.gate_rejected.items())),
        "dataset_sha256": run.dataset_sha256,
        "models": out,
    }


CORRECTLY_SPECIFIED_FOR_NEGBIN = ("smooth", "erratic", "censored", "gappy")


def recovery_failures(summaries: list[dict[str, Any]]) -> list[str]:
    """Checks of claims the design makes, on whichever regimes were run. Empty means all hold.

    None of these asserts an accuracy figure; each would fail if the harness, the truth or a
    model contract were broken.
    """
    failures: list[str] = []
    by_name = {s["regime"]: s["models"] for s in summaries}
    for regime, models in by_name.items():
        for model, e in models.items():
            ratio = e["loss_vs_oracle"]
            if ratio is not None and not ratio > 1:  # I-E8: true quantiles minimise pinball
                failures.append(f"{regime}/{model}: beat the true distribution ({ratio:.4f})")
            counts = e["counts"]
            if e.get("calibration") and counts["missing"] and regime != "gappy":
                failures.append(f"{regime}/{model}: missing actuals where none were generated")
    for regime in CORRECTLY_SPECIFIED_FOR_NEGBIN:
        if regime in by_name:
            under = [c["interval"] for c in by_name[regime]["negbin"].get("calibration", [])
                     if c["verdict"] == "under_covering"]  # fmt: skip
            if under:
                failures.append(f"{regime}/negbin: intervals {under} under-cover (V6 claim)")
    if "censored" in by_name:
        for model, e in by_name["censored"].items():
            if e["folds_scored"] and not e["counts"]["censored"]:
                failures.append(f"censored/{model}: censored targets were not reported apart")
    if "gappy" in by_name:
        for model, e in by_name["gappy"].items():
            if e["folds_scored"] and not e["counts"]["missing"]:
                failures.append(f"gappy/{model}: missing actuals were not counted")
    if "level_shift" in by_name:  # negative control: stationarity broken, so under-coverage
        for model, e in by_name["level_shift"].items():
            eighty = [c for c in e.get("calibration", []) if c["interval"] == "80"]
            if eighty and eighty[0]["verdict"] != "under_covering":
                failures.append(f"level_shift/{model}: negative control did not under-cover")
    if "lumpy" in by_name:
        heavy = by_name["lumpy"]["negbin"]["unavailable"].get("failed:heavy_tail_posterior", 0)
        if heavy < by_name["lumpy"]["negbin"]["folds"] // 2:
            failures.append("lumpy/negbin: the heavy-tail guard refused fewer than half the folds")
    return failures
