"""Cumulative windows (design 5.4; task 16; I-F10, I-F12, I-F17, I-F19). Synthetic data.

Monte Carlo tolerances: with N = 10,000 paths the empirical level of a quantile has standard
deviation sqrt(u (1 - u) / N), at most 0.005; tests allow 4 of them (0.02).
"""

from __future__ import annotations

import math
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from typing import Any

import numpy as np
import pytest

from memreda.core.random import CounterRandom
from memreda.core.random_np import uniform_array
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.models.base import ForecastResult, validate_result
from memreda.forecasting.domain.models.historical_mean import HistoricalMean
from memreda.forecasting.domain.models.negbin import NegBin, negbin_draws
from memreda.forecasting.domain.models.tsb_empirical import (
    TsbEmpirical,
    effective_sizes,
    occurrence_counts,
    tsb_draws,
)
from memreda.forecasting.domain.quantiles import LEVELS, InvalidDistribution
from memreda.forecasting.domain.series import profile_series
from memreda.forecasting.domain.windows import MC_PATHS, windows_from_paths
from tests.fixtures.synthetic.forecasting import ORIGIN, build

CFG = ForecastConfig()
MCFG = ModelConfig()
MC_TOL = 4 * 0.005
SMOOTH = [3, 5, 4, 6, 9, 12, 2, 4, 1, 7] * 5  # 50 days: one negbin group (< 8 per weekday)
SPARSE: list[Any] = (["z"] * 5 + [3] + ["z"] * 3 + [1, "m", "z", 2, "z"]) * 6


def forecast(
    model: Any, tokens: list[Any], horizon: int = 7, seed: int = 4, **kw: Any
) -> ForecastResult:
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    result = model.forecast(view, profile, horizon, kw.get("cfg", MCFG), CounterRandom(seed))
    assert isinstance(result, ForecastResult), result
    validate_result(result, origin=ORIGIN, horizon=horizon, is_discrete=True)
    return result


@pytest.mark.invariant("I-F10")
def test_window_quantiles_are_not_sums_of_daily_quantiles() -> None:
    """Design 5.4 counterexample: two independent Bernoulli(0.2) days. Each day's 0.75-quantile
    is 0, so the sum of daily quantiles is 0, but P(C_2 = 0) = 0.64 < 0.75: the window's
    0.75-quantile is 1."""
    u = np.column_stack(
        [uniform_array(CounterRandom(9).spawn("d", h), 0, MC_PATHS) for h in (1, 2)]
    )
    days = (u > 0.8).astype(np.int64)
    windows = windows_from_paths(
        days, daily_means=[Fraction(1, 5)] * 2, scale=1, dependence="independent days"
    )
    q75 = LEVELS.index(Fraction(3, 4))
    assert windows[0].quantiles[q75] == 0
    assert windows[1].quantiles[q75] == 1
    assert windows[1].mean == Fraction(2, 5)


MODELS = [(NegBin(), SMOOTH), (TsbEmpirical(), SPARSE)]


@pytest.mark.invariant("I-F10")
@pytest.mark.parametrize(("model", "tokens"), MODELS, ids=["negbin", "tsb_empirical"])
def test_a_one_day_window_is_the_daily_marginal_within_monte_carlo_error(
    model: Any, tokens: list[Any]
) -> None:
    """Each window quantile must be a valid daily quantile at a level within 0.02."""
    result = forecast(model, tokens)
    daily, window = result.days[0].distribution, result.windows[0]  # type: ignore[index]
    for level, q in zip(LEVELS, window.quantiles, strict=True):
        assert float(daily.cdf(q)) >= float(level) - MC_TOL, (level, q)
        if q > 0:
            assert float(daily.cdf(q - 1)) < float(level) + MC_TOL, (level, q)


@pytest.mark.invariant("I-F10")
@pytest.mark.invariant("I-F17")
@pytest.mark.parametrize(("model", "tokens"), MODELS, ids=["negbin", "tsb_empirical"])
def test_window_means_are_analytic_sums_and_every_window_states_its_method(
    model: Any, tokens: list[Any]
) -> None:
    result = forecast(model, tokens, horizon=14)
    assert result.windows is not None
    assert "window_mc" in result.flags
    running = Fraction(0)
    for window, day in zip(result.windows, result.days, strict=True):
        running += day.distribution.mean_exact()
        assert window.mean == running  # exact, not a Monte Carlo mean
        assert window.method == "mc_cumulative_samples"
        assert window.mc_paths == MC_PATHS
        assert window.unsupported_levels == ()  # N * 0.01 = 100 meets the tail-count rule
        assert "independent" in window.dependence


@pytest.mark.invariant("I-F19")
@pytest.mark.parametrize(("model", "tokens"), MODELS, ids=["negbin", "tsb_empirical"])
def test_windows_grow_with_k_and_do_not_change_when_the_horizon_grows(
    model: Any, tokens: list[Any]
) -> None:
    short, long = forecast(model, tokens, horizon=7), forecast(model, tokens, horizon=28)
    assert long.windows is not None
    assert short.windows == long.windows[:7]
    for earlier, later in zip(long.windows, long.windows[1:], strict=False):
        assert all(a <= b for a, b in zip(earlier.quantiles, later.quantiles, strict=True))


@pytest.mark.invariant("I-F12")
@pytest.mark.parametrize(("model", "tokens"), MODELS, ids=["negbin", "tsb_empirical"])
def test_a_seed_changes_the_windows_but_never_the_daily_marginals(
    model: Any, tokens: list[Any]
) -> None:
    a, again, b = (forecast(model, tokens, horizon=14, seed=s) for s in (4, 4, 5))
    assert a == again
    assert [d.distribution for d in a.days] == [d.distribution for d in b.days]
    assert a.windows != b.windows


def moments_within(sums: np.ndarray, mean: float, var: float, sd_units: float = 4.0) -> None:
    """Sample mean and variance against analytic values, within ``sd_units`` standard errors.
    SE(mean) = sqrt(Var / N); SE(variance) = sqrt((m4 - s^4) / N), m4 the sample 4th moment."""
    n = len(sums)
    s_mean, s_var = float(sums.mean()), float(sums.var(ddof=1))
    m4 = float(((sums - s_mean) ** 4).mean())
    assert abs(s_mean - mean) < sd_units * math.sqrt(var / n), (s_mean, mean)
    assert abs(s_var - var) < sd_units * math.sqrt((m4 - s_var**2) / n), (s_var, var)


@pytest.mark.invariant("I-F10")
def test_negbin_window_moments_equal_the_shared_level_oracle() -> None:
    """Design 5.4, one group: E = k r b / (a - 1);
    Var = k r b (a + b - 1) / ((a - 1)(a - 2)) + k^2 r^2 b (a + b - 1) / ((a - 1)^2 (a - 2))."""
    result = forecast(NegBin(), SMOOTH)
    assert result.params["groups"] == "single"
    d = result.days[0].distribution
    r, a, b, k = d.r, d.a, d.b, 7  # type: ignore[union-attr]
    sums = negbin_draws(result.days, CounterRandom(21)).sum(axis=1).astype(np.float64)
    mean = k * r * b / (a - 1)
    var = k * r * b * (a + b - 1) / ((a - 1) * (a - 2)) + k**2 * r**2 * b * (a + b - 1) / (
        (a - 1) ** 2 * (a - 2)
    )
    moments_within(sums, mean, var)
    # not vacuous: independent days (no shared level) give k * Var(day), which this test
    # tells apart: the gap is more than 6 standard errors of the sample variance
    m4 = float(((sums - sums.mean()) ** 4).mean())
    se_var = math.sqrt((m4 - float(sums.var(ddof=1)) ** 2) / len(sums))
    assert var - k * d.variance_float() > 6 * se_var  # type: ignore[union-attr]


def tsb_parts(result: ForecastResult) -> tuple[Any, tuple[Fraction, Fraction], int]:
    daily = result.days[0].distribution
    view = build(SPARSE).view()
    s1, s0 = occurrence_counts(view, MCFG.tsb_alpha)
    return (
        daily,
        (MCFG.tsb_prior_a + s1, MCFG.tsb_prior_b + s0),
        result.days[0].derivation["n_sizes"],
    )


@pytest.mark.invariant("I-F10")
def test_tsb_window_moments_equal_the_beta_binomial_oracle_with_fixed_sizes() -> None:
    """Sizes held fixed (kappa huge): N_k ~ BetaBinomial(k, a_p, b_p) and
    Var[C_k] = Var(N_k) mu^2 + E[N_k] sigma^2 (design 4.4.5)."""
    result = forecast(TsbEmpirical(), SPARSE)
    daily, (a_p, b_p), n_sizes = tsb_parts(result)
    a, b, k = float(a_p), float(b_p), 7
    p = a / (a + b)
    mu, sigma2 = float(daily.sizes.mean_exact()), float(daily.sizes.variance_exact())
    var_n = k * p * (1 - p) * (a + b + k) / (a + b + 1)
    fixed = tsb_draws(daily, (a_p, b_p), 1e12, result.days, CounterRandom(22), discrete=True)
    sums = fixed.sum(axis=1).astype(np.float64)
    moments_within(sums, k * p * mu, var_n * mu**2 + k * p * sigma2)
    # with size uncertainty the mean is unchanged and the variance is larger
    kappa = effective_sizes(n_sizes, MCFG.tsb_beta)
    uncertain = tsb_draws(daily, (a_p, b_p), kappa, result.days, CounterRandom(22), discrete=True)
    u_sums = uncertain.sum(axis=1).astype(np.float64)
    assert abs(float(u_sums.mean()) - k * p * mu) < 4 * math.sqrt(float(u_sums.var()) / len(u_sums))
    assert float(u_sums.var()) > float(sums.var())


def test_baselines_have_no_windows_and_windows_can_be_switched_off() -> None:
    """Baselines define no joint distribution (window_unavailable: no_joint_distribution)."""
    baseline = forecast(HistoricalMean(), SMOOTH)
    assert baseline.windows is None
    assert "window_mc" not in baseline.flags
    off = replace(MCFG, windows=False)
    for model, tokens in MODELS:
        result = forecast(model, tokens, cfg=off)
        assert result.windows is None
        assert "window_mc" not in result.flags
        on = forecast(model, tokens)
        assert [d.distribution for d in on.days] == [d.distribution for d in result.days]


def test_a_window_that_shrinks_with_k_is_rejected() -> None:
    result = forecast(NegBin(), SMOOTH)
    assert result.windows is not None
    first, second, *rest = result.windows
    broken = replace(result, windows=(second, replace(first, days=2), *rest))
    with pytest.raises(InvalidDistribution):
        validate_result(broken, origin=ORIGIN, horizon=7, is_discrete=True)
    wrong_mean = replace(result, windows=(replace(first, mean=first.mean + 1), second, *rest))
    with pytest.raises(InvalidDistribution, match="window_mean"):
        validate_result(wrong_mean, origin=ORIGIN, horizon=7, is_discrete=True)


def test_kilogram_windows_are_exact_sums_of_observed_sizes() -> None:
    tokens = [Decimal("0.25"), 0, Decimal("1.5"), 0, 0, Decimal("0.75"), 0] * 8
    series = build(tokens, is_discrete=False, base_unit="kg")
    view, profile = series.view(), profile_series(series, CFG)
    result = TsbEmpirical().forecast(view, profile, 7, MCFG, CounterRandom(3))
    assert isinstance(result, ForecastResult)
    validate_result(result, origin=ORIGIN, horizon=7, is_discrete=False)
    for window in result.windows or ():
        for q in window.quantiles:
            assert (q * 4) == (q * 4).to_integral_value()  # sums of quarter kilograms
