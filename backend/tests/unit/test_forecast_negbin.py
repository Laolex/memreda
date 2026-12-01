"""``negbin`` by hand, its failures, and its flags (design 4.4.4; task 14). Synthetic data."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.families import BetaNegativeBinomial, GammaPoissonNB
from memreda.forecasting.domain.models.base import ForecastResult, ModelFailure, validate_result
from memreda.forecasting.domain.models.negbin import NegBin, level_posterior
from memreda.forecasting.domain.series import profile_series
from tests.fixtures.synthetic.forecasting import ORIGIN, build

CFG = ForecastConfig()
FLAT = replace(ModelConfig(), negbin_half_life_days=10**9)  # weights all ~1: hand-checkable


def fit(
    tokens: list[Any], cfg: ModelConfig = FLAT, horizon: int = 7
) -> ForecastResult | ModelFailure:
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    model = NegBin()
    verdict = model.eligibility(view, profile, horizon, cfg)
    assert verdict.eligible, verdict.reasons
    result = model.forecast(view, profile, horizon, cfg, CounterRandom(1))
    if isinstance(result, ForecastResult):
        validate_result(result, origin=ORIGIN, horizon=horizon, is_discrete=True)
    return result


def produced(tokens: list[Any], cfg: ModelConfig = FLAT, horizon: int = 7) -> ForecastResult:
    result = fit(tokens, cfg, horizon)
    assert isinstance(result, ForecastResult), result
    return result


def test_parameters_by_hand_on_a_tiny_unweighted_series() -> None:
    """28 days alternating 2 and 8: one group (4 per weekday < 8). With unit weights
    m = 5, sample variance s^2 = 28 * 9 / 27, phi = (s^2 - m) / m^2 = 13/75,
    r = 75/13, a = r * 28, b = 1/2 + 28 * 5."""
    result = produced([2, 8] * 14)
    assert "weekday_groups_disabled" in result.flags
    phi = 13 / 75
    assert float(result.params["phi_hat"]) == pytest.approx(phi, rel=1e-6)
    day = result.days[0]
    assert isinstance(day.distribution, BetaNegativeBinomial)
    assert day.distribution.r == pytest.approx(1 / phi, rel=1e-6)
    assert day.distribution.a == pytest.approx(28 / phi, rel=1e-6)
    assert day.distribution.b == pytest.approx(0.5 + 140, rel=1e-6)
    assert day.derivation["branch"] == "beta_nb"
    # exact posterior predictive mean r b / (a - 1); above m_hat = 5 by level uncertainty
    assert day.distribution.mean_float() == pytest.approx(140.5 / (28 - phi), rel=1e-6)


def test_seven_weekday_groups_need_eight_usable_days_each() -> None:
    weekly = [3, 5, 4, 6, 9, 12, 2]
    with_groups = produced(weekly * 8)  # 56 days: 8 per weekday
    assert "weekday_groups_disabled" not in with_groups.flags
    assert with_groups.params["groups"] == "weekday"
    groups = {d.derivation["group"] for d in with_groups.days}
    assert groups == set(range(7))
    for d in with_groups.days:  # each target day uses its own weekday's group
        assert d.derivation["group"] == d.target_date.weekday()
    short = produced(weekly * 8, cfg=replace(FLAT, negbin_weekday_min_usable=9))
    assert short.params["groups"] == "single"
    one_less = produced(["m"] + weekly[1:] + weekly * 7)  # first weekday now has 7 usable days
    assert one_less.params["groups"] == "single"
    assert "weekday_groups_disabled" in short.flags


def test_underdispersed_sales_use_the_gamma_poisson_limit_and_say_so() -> None:
    result = produced([5, 5, 6, 5, 4, 5, 5] * 5)  # far less variable than Poisson
    assert {"underdispersed_clamped", "poisson_gamma_limit"} <= result.flags
    assert float(result.params["phi_hat"]) == 0.0
    day = result.days[0]
    assert isinstance(day.distribution, GammaPoissonNB)
    # Gamma(1/2 + S, W): with unit weights S = 35 * m_hat and W = 35
    assert day.distribution.rate == pytest.approx(35, rel=1e-6)
    assert day.distribution.shape == pytest.approx(0.5 + 35 * 5, rel=1e-6)


def test_heavy_overdispersion_on_little_data_is_a_typed_heavy_tail_failure() -> None:
    # 28 unit-weight days, 10 positive: phi is clipped at 10, so a = W / phi = 2.8 <= 3
    tokens = [0] * 13 + [40, 1, 0, 1, 0, 60, 0, 2, 0, 1, 1, 0, 200, 1, 3]
    result = fit(tokens)
    assert isinstance(result, ModelFailure)
    assert result.code == "heavy_tail_posterior"
    assert "a = " in result.detail


def test_a_weekday_with_only_zeros_is_a_degenerate_level_failure() -> None:
    tokens = [3, 5, 4, 6, 9, 12, 0] * 8  # Sundays always zero
    result = fit(tokens)
    assert isinstance(result, ModelFailure)
    assert result.code == "degenerate_level"


def test_plan_b_is_the_plug_in_nb2_with_its_caution_flag() -> None:
    plug = produced([2, 8] * 14, cfg=replace(FLAT, negbin_variant="plugin"))
    assert "parameter_uncertainty_ignored" in plug.flags
    day = plug.days[0]
    assert isinstance(day.distribution, GammaPoissonNB)
    assert day.distribution.mean_float() == pytest.approx(5.0, rel=1e-6)
    assert day.distribution.variance_float() == pytest.approx(5 + 13 / 75 * 25, rel=1e-6)
    posterior = produced([2, 8] * 14).days[0].distribution
    assert isinstance(posterior, BetaNegativeBinomial)
    # level uncertainty only widens: the posterior predictive variance is larger
    assert posterior.variance_float() > day.distribution.variance_float()


def test_negbin_is_discrete_only_and_needs_ten_positive_days() -> None:
    series = build([1, 0, 0] * 10)  # 10 positive days in 30
    view, profile = series.view(), profile_series(series, CFG)
    assert NegBin().eligibility(view, profile, 7, ModelConfig()).eligible
    series = build([1, 0, 0] * 9 + [0, 0, 0])  # 9 positive
    view, profile = series.view(), profile_series(series, CFG)
    assert "too_few_positive_days" in NegBin().eligibility(view, profile, 7, ModelConfig()).reasons
    kg = build([1, 2] * 20, is_discrete=False, base_unit="kg")
    view, profile = kg.view(), profile_series(kg, CFG)
    assert "unit_not_supported" in NegBin().eligibility(view, profile, 7, ModelConfig()).reasons


def test_the_level_posterior_is_the_conjugate_update() -> None:
    assert level_posterior(2.0, 10.0, 30.0) == (20.0, 30.5)  # Jeffreys Beta(0, 1/2)
    assert level_posterior(2.0, 10.0, 30.0, prior_a=3.0, prior_b=4.0) == (23.0, 34.0)


@pytest.mark.invariant("I-F7")
def test_weights_follow_calendar_distance_so_a_gap_changes_them() -> None:
    """Half-life 28 days: a value d days before the origin has weight 2^(-d/28). With 20
    missing days between the old and recent sales, the old days weigh less than they would
    if the gap were deleted and positions renumbered."""
    old, recent = [10] * 14, [2, 3] * 7
    gappy = produced(old + ["m"] * 20 + recent, cfg=ModelConfig(), horizon=1)
    weights = {o: 2.0 ** (-o / 28) for o in range(48)}  # offset 0 is the origin
    recent_offsets, old_offsets = range(14), range(34, 48)
    values = dict(zip(recent_offsets, reversed(recent), strict=True))
    values.update(dict(zip(old_offsets, reversed(old), strict=True)))
    m_hat = sum(weights[o] * v for o, v in values.items()) / sum(weights[o] for o in values)
    assert float(gappy.days[0].derivation["m_hat"]) == pytest.approx(m_hat, rel=1e-12)
    compressed = produced(old + recent, cfg=ModelConfig(), horizon=1)
    assert float(compressed.days[0].derivation["m_hat"]) > m_hat + 0.5  # not the same thing
