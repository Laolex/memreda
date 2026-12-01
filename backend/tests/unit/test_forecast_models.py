"""Baseline models: hand-computed cases, calendar anchors, eligibility matrix (all synthetic)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.eligibility import basic_reasons, matrix
from memreda.forecasting.domain.models.base import ForecastResult, ModelFailure, validate_result
from memreda.forecasting.domain.models.historical_mean import HistoricalMean
from memreda.forecasting.domain.models.naive import Naive
from memreda.forecasting.domain.models.seasonal_naive import SeasonalNaive
from memreda.forecasting.domain.quantiles import InvalidDistribution
from memreda.forecasting.domain.series import SeriesProfile, SeriesView, profile_series
from tests.fixtures.synthetic.forecasting import (
    ORIGIN,
    WEEKLY,
    build,
    evidence_before_window,
    weekly_tokens,
)

D = Decimal
CFG = ForecastConfig()
MCFG = ModelConfig()
RNG = CounterRandom(11)


def emp(day: Any) -> Empirical:
    """The baselines' distribution is always an ``Empirical``; narrow the family union."""
    assert isinstance(day.distribution, Empirical)
    return day.distribution


def prepared(tokens: list[Any], **kw: Any) -> tuple[SeriesView, SeriesProfile]:
    series = build(tokens, **kw)
    return series.view(), profile_series(series, CFG)


def run(model: Any, tokens: list[Any], horizon: int = 14, **kw: Any) -> ForecastResult:
    view, profile = prepared(tokens, **kw)
    verdict = model.eligibility(view, profile, horizon, MCFG)
    assert verdict.eligible, verdict.reasons
    result = model.forecast(view, profile, horizon, MCFG, RNG)
    assert isinstance(result, ForecastResult), result
    validate_result(result, origin=ORIGIN, horizon=horizon, is_discrete=view.is_discrete)
    return result


# ---------------------------------------------------------------- historical mean
def test_historical_mean_by_hand() -> None:
    result = run(HistoricalMean(), [1, 2, 3, 4, 5] * 4)
    assert len(result.days) == 14
    for step, day in enumerate(result.days, start=1):
        assert day.horizon_step == step
        assert day.target_date == ORIGIN + timedelta(days=step)
        assert day.quantiles() == tuple(D(v) for v in (1, 1, 1, 2, 3, 4, 5, 5, 5))
        assert day.mean == D("3.000000")
    assert {"weekday_effect_not_modelled", "tail_levels_extrapolated"} == result.flags
    assert result.windows is None  # no joint distribution is defined (R10.4)


def test_historical_mean_uses_only_the_recent_calendar_window() -> None:
    # 100 days of value 50, then 56 days of value 3: only the last 56 calendar days count
    result = run(HistoricalMean(), [50] * 100 + [3] * 56)
    assert set(result.days[0].quantiles()) == {D(3)}
    assert result.params["sample_size"] == 56


def test_historical_mean_window_is_calendar_days_so_gaps_shrink_the_sample() -> None:
    tokens: list[Any] = [7] * 60
    for i in range(0, 56, 2):  # blank every other day inside the last 56
        tokens[-1 - i - 1] = "m"
    view, profile = prepared(tokens)
    result = HistoricalMean().forecast(view, profile, 7, MCFG, RNG)
    assert isinstance(result, ForecastResult)
    assert result.params["sample_size"] == 28  # not 56: missing days are not made up


# ---------------------------------------------------------------- seasonal naive
def test_a_periodic_series_is_forecast_by_the_same_weekday_of_the_last_week() -> None:
    result = run(SeasonalNaive(), weekly_tokens(70))
    for day in result.days:
        expected = WEEKLY[day.target_date.weekday()]
        assert set(day.quantiles()) == {D(expected)}  # every residual is 0 in a periodic series
        assert day.mean == D(expected)
        anchor = date.fromisoformat(day.derivation["anchor"])
        assert anchor.weekday() == day.target_date.weekday()
        assert anchor <= ORIGIN
        assert day.derivation["lag_days"] == (7 if day.horizon_step <= 7 else 14)
    assert result.params["weeks_back_used"] == [1, 2]


def test_seasonal_residuals_match_an_independent_brute_force_definition() -> None:
    # weekly pattern plus bumps on a few days so the lag-7 residuals are not all zero
    tokens = weekly_tokens(70)
    for position, bump in ((10, 3), (17, -2), (31, 5), (45, 1), (52, 4), (66, -3)):
        tokens[position] = max(0, tokens[position] + bump)
    view, profile = prepared(tokens)
    values = {d: v for d, v in view.usable()}
    result = SeasonalNaive().forecast(view, profile, 7, MCFG, RNG)
    assert isinstance(result, ForecastResult)
    for day in result.days:
        anchor = day.target_date - timedelta(days=7)
        residuals = [
            values[d + timedelta(days=7)] - values[d]
            for d in values
            if d + timedelta(days=7) in values
        ]
        expected: dict[Decimal, int] = {}
        for e in residuals:
            sample = max(D(0), values[anchor] + e)
            expected[sample] = expected.get(sample, 0) + 1
        assert dict(zip(emp(day).values, emp(day).counts, strict=True)) == expected
    assert len(residuals) == day.derivation["n_pairs"] == 63


@pytest.mark.invariant("I-F7")
def test_residuals_on_a_gappy_series_are_calendar_pairs_not_position_pairs() -> None:
    """Gaps break the equivalence of "7 usable values apart" and "7 days apart"."""
    tokens = weekly_tokens(80)
    for position in (5, 6, 7, 20, 21, 33, 40, 41, 42, 55, 60):
        tokens[position] = "m"
    tokens[48] = ("c", 400)
    tokens[67] = "z"
    view, profile = prepared(tokens)
    values = {d: v for d, v in view.usable()}
    result = SeasonalNaive().forecast(view, profile, 7, MCFG, RNG)
    assert isinstance(result, ForecastResult)
    for day in result.days:
        anchor = day.target_date - timedelta(days=7)
        assert anchor in values
        residuals = [
            values[d + timedelta(days=7)] - values[d]
            for d in values
            if d + timedelta(days=7) in values
        ]
        expected: dict[Decimal, int] = {}
        for e in residuals:
            sample = max(D(0), values[anchor] + e)
            expected[sample] = expected.get(sample, 0) + 1
        assert dict(zip(emp(day).values, emp(day).counts, strict=True)) == expected
        assert day.derivation["n_pairs"] == len(residuals)
    assert len(residuals) < 73  # the gaps really removed pairs


def test_a_masked_anchor_moves_one_week_further_back_not_to_a_neighbouring_day() -> None:
    tokens = weekly_tokens(70)
    # origin is ORIGIN; the anchor of the first target (ORIGIN + 1 day) is ORIGIN - 6 days
    first_anchor = ORIGIN + timedelta(days=1) - timedelta(days=7)
    position = len(tokens) - 1 - (ORIGIN - first_anchor).days
    tokens[position] = "m"
    result = run(SeasonalNaive(), tokens)
    first = result.days[0]
    assert date.fromisoformat(first.derivation["anchor"]) == first_anchor - timedelta(days=7)
    assert first.derivation["lag_days"] == 14
    assert first.target_date.weekday() == date.fromisoformat(first.derivation["anchor"]).weekday()


def test_a_censored_anchor_is_masked_too() -> None:
    tokens = weekly_tokens(70)
    anchor = ORIGIN + timedelta(days=1) - timedelta(days=7)
    tokens[len(tokens) - 1 - (ORIGIN - anchor).days] = ("c", 999)
    result = run(SeasonalNaive(), tokens)
    assert date.fromisoformat(result.days[0].derivation["anchor"]) == anchor - timedelta(days=7)
    assert all(max(d.quantiles()) < D(999) for d in result.days)  # the censored 999 is never used


def test_without_any_usable_same_weekday_within_three_weeks_the_model_is_ineligible() -> None:
    tokens = weekly_tokens(70)
    target = ORIGIN + timedelta(days=1)
    for weeks in (1, 2, 3):
        tokens[len(tokens) - 1 - (ORIGIN - (target - timedelta(days=7 * weeks))).days] = "m"
    view, profile = prepared(tokens)
    verdict = SeasonalNaive().eligibility(view, profile, 14, MCFG)
    assert not verdict.eligible
    assert f"missing_seasonal_anchor:{target.isoformat()}" in verdict.reasons
    # and asking for the forecast anyway is a typed failure, never an exception
    failure = SeasonalNaive().forecast(view, profile, 14, MCFG, RNG)
    assert isinstance(failure, ModelFailure)
    assert failure.code == "ineligible_input"


def test_a_short_horizon_needs_only_the_first_week_back() -> None:
    result = run(SeasonalNaive(), weekly_tokens(40), horizon=3)
    assert [d.derivation["lag_days"] for d in result.days] == [7, 7, 7]


def test_seasonal_naive_flags_tail_extrapolation_only_with_few_pairs() -> None:
    few = run(SeasonalNaive(), weekly_tokens(40), horizon=7)  # about 33 pairs at lag 7
    assert "tail_levels_extrapolated" in few.flags
    many = run(SeasonalNaive(), weekly_tokens(182), horizon=7)  # 175 pairs
    assert "tail_levels_extrapolated" not in many.flags
    assert "weekday_effect_not_modelled" not in many.flags  # the anchor carries the weekday


# ---------------------------------------------------------------- naive
def test_naive_by_hand_on_an_alternating_series() -> None:
    # 2, 4, 2, 4, ... with 4 on the origin. Lag-1 residuals: 20 of +2 (2 -> 4), 19 of -2 (4 -> 2).
    tokens: list[Any] = [2 if i % 2 == 0 else 4 for i in range(40)]
    result = run(Naive(), tokens)
    first, second = result.days[0], result.days[1]
    assert (emp(first).values, emp(first).counts) == ((D(2), D(6)), (19, 20))
    assert first.quantiles()[4] == D(6)  # median: cumulative 19/39 < 0.5, so the next value
    assert first.derivation == {"anchor": ORIGIN.isoformat(), "lag_days": 1, "n_pairs": 39}
    # lag 2 compares days of equal parity: every residual is 0, so the forecast is exactly 4
    assert (emp(second).values, emp(second).counts) == ((D(4),), (38,))
    assert "weekday_effect_not_modelled" in result.flags


def test_naive_lag_is_calendar_distance_from_the_last_usable_day() -> None:
    tokens: list[Any] = [2 if i % 2 == 0 else 4 for i in range(38)] + ["m", "m"]
    view, profile = prepared(tokens)
    assert profile.last_usable == ORIGIN - timedelta(days=2)
    result = Naive().forecast(view, profile, 5, MCFG, RNG)
    assert isinstance(result, ForecastResult)
    assert [d.derivation["lag_days"] for d in result.days] == [3, 4, 5, 6, 7]
    assert all(
        d.derivation["anchor"] == (ORIGIN - timedelta(days=2)).isoformat() for d in result.days
    )


def test_naive_with_too_few_pairs_at_some_lag_is_ineligible_with_that_lag() -> None:
    # 22 usable days: lag l has 22 - l pairs; lag 3 is the first below 20
    view, profile = prepared([3] * 22)
    verdict = Naive().eligibility(view, profile, 14, MCFG)
    assert not verdict.eligible
    assert verdict.reasons == ("too_few_residual_pairs:3",)


# ---------------------------------------------------------------- units
def test_a_continuous_unit_keeps_fractions_and_a_discrete_unit_never_gets_them() -> None:
    kg = [D("2.5"), D("3.25"), D("1")] * 10
    result = run(HistoricalMean(), kg, is_discrete=False, base_unit="kg")
    assert {D("1"), D("2.5"), D("3.25")} == set(emp(result.days[0]).values)
    assert result.days[0].mean == D("2.250000")
    each = run(SeasonalNaive(), weekly_tokens(70))
    for day in each.days:
        assert all(q == q.to_integral_value() for q in day.quantiles())


def test_residual_models_keep_fractional_quantities_exactly() -> None:
    """Products sold by weight: residual forecasts keep every decimal, compared with an
    independent calendar definition. Found missing by the fault-injection suite."""
    kilos = [D("2.375"), D("1.5"), D("3.125"), D("0.75"), D("2.5"), D("4.25"), D("1.875")]
    tokens: list[Any] = [kilos[i % 7] + D("0.001") * (i % 5) for i in range(70)]
    view, profile = prepared(tokens, is_discrete=False, base_unit="kg")
    values = dict(view.usable())
    for model in (SeasonalNaive(), Naive()):
        result = model.forecast(view, profile, 7, MCFG, RNG)
        assert isinstance(result, ForecastResult)
        for day in result.days:
            anchor = date.fromisoformat(day.derivation["anchor"])
            lag = day.derivation["lag_days"]
            expected: dict[Decimal, int] = {}
            for d, v in values.items():
                later = d + timedelta(days=lag)
                if later in values:
                    sample = max(D(0), values[anchor] + values[later] - v)
                    expected[sample] = expected.get(sample, 0) + 1
            got = dict(zip(emp(day).values, emp(day).counts, strict=True))
            assert got == expected
            assert any(q != q.to_integral_value() for q in emp(day).values)


def test_quantities_never_go_below_zero_even_when_residuals_are_negative() -> None:
    # anchor 1, residuals down to -9: the sum is clipped at 0, never negative
    tokens: list[Any] = [10, 1] * 20
    result = run(SeasonalNaive(), tokens, horizon=2)
    assert all(min(emp(d).values) >= 0 for d in result.days)


# ---------------------------------------------------------------- the eligibility matrix
def test_the_matrix_is_data_driven_by_the_model_config() -> None:
    rows = matrix(MCFG)
    assert set(rows) == {"seasonal_naive", "historical_mean", "naive", "negbin", "tsb_empirical"}
    tsb = rows["tsb_empirical"]  # design 4.3: any unit, n >= 14, >= 3 positive, primary only
    assert (tsb.discrete_only, tsb.min_usable, tsb.min_positive) == (False, 14, 3)
    nb = rows["negbin"]  # design 4.3: discrete only, n >= 28, >= 10 positive, primary only
    assert (nb.discrete_only, nb.min_usable, nb.min_positive) == (True, 28, 10)
    assert (nb.last_usable_within_days, nb.roles) == (7, ("primary",))
    assert rows["seasonal_naive"].min_usable == 28
    assert rows["historical_mean"].min_usable == 14
    assert rows["naive"].min_usable == 21
    assert rows["naive"].last_usable_within_days == 3
    assert rows["seasonal_naive"].needs_seasonal_anchor
    assert rows["seasonal_naive"].needs_residual_pairs
    assert not rows["historical_mean"].needs_residual_pairs
    assert rows["seasonal_naive"].roles == ("primary", "baseline")
    changed = matrix(ModelConfig(seasonal_naive_min_usable=40))
    assert changed["seasonal_naive"].min_usable == 40


CASES: list[tuple[str, str, list[Any], str]] = [
    # (model, label, tokens, expected reason)
    ("seasonal_naive", "too few usable days", weekly_tokens(27), "too_few_usable_days"),
    ("historical_mean", "too few usable days", [4] * 13, "too_few_usable_days"),
    ("naive", "too few usable days", [4] * 20, "too_few_usable_days"),
    ("seasonal_naive", "no sales", [0] * 40, "too_few_positive_days"),
    ("historical_mean", "no sales", [0] * 40, "too_few_positive_days"),
    ("naive", "no sales", [0] * 40, "too_few_positive_days"),
    ("seasonal_naive", "stale", [*weekly_tokens(60)[:-7], *["m"] * 7], "stale_for_model"),
    ("historical_mean", "stale", [*[4] * 33, *["m"] * 7], "stale_for_model"),
    ("naive", "stale", [*[4] * 37, *["m"] * 3], "stale_for_model"),
    ("naive", "mostly missing", [4, "m", "m"] * 15, "low_usable_fraction"),
]


@pytest.mark.parametrize(("model_id", "label", "tokens", "reason"), CASES)
def test_each_unmet_condition_is_reported_by_its_reason_code(
    model_id: str, label: str, tokens: list[Any], reason: str
) -> None:
    models: dict[str, Any] = {
        "seasonal_naive": SeasonalNaive(),
        "historical_mean": HistoricalMean(),
        "naive": Naive(),
    }
    view, profile = prepared(tokens, exposure=None)
    verdict = models[model_id].eligibility(view, profile, 7, MCFG)
    assert not verdict.eligible, label
    assert reason in verdict.reasons, (label, verdict.reasons)


def test_exactly_half_of_the_span_usable_is_enough_and_just_below_is_not() -> None:
    half_view, half_profile = prepared([4, "m"] * 22)  # 22 of 44 days usable
    assert (
        "low_usable_fraction" not in Naive().eligibility(half_view, half_profile, 7, MCFG).reasons
    )
    below_view, below_profile = prepared([4, "m", "m"] * 15)  # 15 of 45
    assert "low_usable_fraction" in Naive().eligibility(below_view, below_profile, 7, MCFG).reasons


def test_a_naive_series_that_ends_two_days_ago_is_still_eligible_within_three_days() -> None:
    view, profile = prepared([*[4] * 38, "m", "m"])
    assert Naive().eligibility(view, profile, 7, MCFG).eligible
    view, profile = prepared([*[4] * 37, "m", "m", "m"])
    assert "stale_for_model" in Naive().eligibility(view, profile, 7, MCFG).reasons


def test_all_reasons_are_listed_when_several_conditions_fail() -> None:
    _, profile = prepared([0] * 10)
    reasons = basic_reasons(matrix(MCFG)["seasonal_naive"], profile, is_discrete=True)
    assert reasons == ["too_few_usable_days", "too_few_positive_days"]


def test_a_healthy_series_is_eligible_for_every_baseline() -> None:
    view, profile = prepared(weekly_tokens(90))
    for model in (SeasonalNaive(), HistoricalMean(), Naive()):
        assert model.eligibility(view, profile, 14, MCFG).eligible


def test_the_exposure_policy_changes_what_a_model_sees() -> None:
    from memreda.forecasting.domain.series import window_only_exposure
    from tests.fixtures.synthetic.forecasting import days_from_tokens

    tokens: list[Any] = ["z"] * 20 + weekly_tokens(40)[20:]
    evidence = window_only_exposure(days_from_tokens(tokens))
    masked, _ = prepared(tokens, exposure=evidence)
    kept, _ = prepared(tokens, exposure=evidence_before_window())
    assert masked.n_usable < kept.n_usable  # early covered zeros were left out, not counted


@pytest.mark.invariant("I-F5")
def test_validate_result_rejects_a_misaligned_or_short_result() -> None:
    result = run(HistoricalMean(), [4] * 30, horizon=5)
    with pytest.raises(InvalidDistribution, match="wrong_horizon_length"):
        validate_result(result, origin=ORIGIN, horizon=6, is_discrete=True)
    with pytest.raises(InvalidDistribution, match="misaligned_target"):
        validate_result(result, origin=ORIGIN + timedelta(days=1), horizon=5, is_discrete=True)
