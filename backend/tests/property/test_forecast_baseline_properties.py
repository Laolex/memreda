"""Property tests of the baseline models and policy over arbitrarily gappy series.

I-F1, I-F2, I-F3, I-F4, I-F7, I-F8, I-F9, I-F13. All data is synthetic.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.gates import Outcome
from memreda.forecasting.domain.models.base import ForecastResult, validate_result
from memreda.forecasting.domain.models.historical_mean import HistoricalMean
from memreda.forecasting.domain.models.naive import Naive
from memreda.forecasting.domain.models.seasonal_naive import SeasonalNaive
from memreda.forecasting.domain.series import (
    ExposureBasis,
    ExposureEvidence,
    SeriesContractError,
    build_series,
    profile_series,
)
from tests.fixtures.synthetic.forecasting import (
    ORIGIN,
    WEEKLY,
    build,
    day_input,
    days_from_tokens,
    evidence_before_window,
    forecast,
)

CFG = ForecastConfig()
MCFG = ModelConfig()
MODELS = (SeasonalNaive(), HistoricalMean(), Naive())


def emp(day: Any) -> Empirical:
    """The baselines' distribution is always an ``Empirical``; narrow the family union."""
    assert isinstance(day.distribution, Empirical)
    return day.distribution


@st.composite
def gappy_weekly(draw: st.DrawFn, *, min_days: int = 14, max_days: int = 120) -> list[Any]:
    """A weekly rhythm with noise, missing days, coverage zeros and stockout days."""
    n = draw(st.integers(min_days, max_days))
    kinds = draw(
        st.lists(
            st.sampled_from(["v"] * 12 + ["m"] * 2 + ["z", "c"]),
            min_size=n,
            max_size=n,
        )
    )
    noise = draw(st.lists(st.integers(0, 6), min_size=n, max_size=n))
    out: list[Any] = []
    for i, (kind, extra) in enumerate(zip(kinds, noise, strict=True)):
        day = ORIGIN - timedelta(days=n - 1 - i)
        value = WEEKLY[day.weekday()] + extra
        out.append({"v": value, "m": "m", "z": "z", "c": ("c", value)}[kind])
    return out


horizons = st.integers(1, 28)
seeds = st.integers(0, 2**62)


# ---------------------------------------------------------------- totality and validity
@pytest.mark.invariant("I-F13")
@pytest.mark.invariant("I-F2")
@pytest.mark.invariant("I-F3")
@pytest.mark.invariant("I-F9")
@given(tokens=gappy_weekly(), horizon=horizons, seed=seeds)
def test_the_policy_is_total_and_every_produced_result_is_valid(
    tokens: list[Any], horizon: int, seed: int
) -> None:
    out = forecast(tokens, horizon=horizon, seed=seed)
    assert out.primary.outcome in (Outcome.PRODUCED, Outcome.NOT_PRODUCED)
    for role in (out.primary, out.baseline):
        if role is None or role.result is None:
            continue
        validate_result(role.result, origin=ORIGIN, horizon=horizon, is_discrete=True)
        for day in role.result.days:
            qs = day.quantiles()
            assert list(qs) == sorted(qs)
            assert all(q >= 0 and q == q.to_integral_value() for q in qs)
            assert day.mean >= 0
            assert qs[0] <= day.distribution.mean_exact() <= qs[-1]
    if out.primary.produced:
        assert out.primary.reason_code is None
        assert out.baseline is None or out.baseline.model_id != out.primary.model_id
    else:
        assert out.primary.reason_code is not None
        assert out.primary.result is None
        assert out.baseline is None


@pytest.mark.invariant("I-F13")
@given(
    values=st.lists(
        st.decimals(min_value="0", max_value="100000", places=3, allow_nan=False),
        min_size=30,
        max_size=90,
    ),
    horizon=horizons,
)
def test_continuous_units_give_valid_results_without_forced_integers(
    values: list[Decimal], horizon: int
) -> None:
    out = forecast(values, horizon=horizon, is_discrete=False, base_unit="kg")
    for role in (out.primary, out.baseline):
        if role is not None and role.result is not None:
            validate_result(role.result, origin=ORIGIN, horizon=horizon, is_discrete=False)


# ---------------------------------------------------------------- determinism
@pytest.mark.invariant("I-F4")
@given(tokens=gappy_weekly(), horizon=horizons, a=seeds, b=seeds)
def test_baseline_output_is_a_pure_function_of_the_series(
    tokens: list[Any], horizon: int, a: int, b: int
) -> None:
    assert forecast(tokens, horizon=horizon, seed=a) == forecast(tokens, horizon=horizon, seed=b)


# ---------------------------------------------------------------- calendar semantics
@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(), horizon=horizons)
def test_models_give_identical_results_on_dense_and_sparse_representations(
    tokens: list[Any], horizon: int
) -> None:
    series = build(tokens)
    profile = profile_series(series, CFG)
    rng = CounterRandom(3)
    for model in MODELS:
        dense, sparse = series.view(), series.sparse_view()
        assert model.eligibility(dense, profile, horizon, MCFG) == model.eligibility(
            sparse, profile, horizon, MCFG
        )
        if model.eligibility(dense, profile, horizon, MCFG).eligible:
            assert model.forecast(dense, profile, horizon, MCFG, rng) == model.forecast(
                sparse, profile, horizon, MCFG, rng
            )


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(), horizon=horizons, shift=st.integers(0, 900))
def test_translating_every_date_translates_the_forecast_and_changes_nothing_else(
    tokens: list[Any], horizon: int, shift: int
) -> None:
    """Weekdays are relabelled by a non-multiple-of-7 shift; the quantiles must not move."""
    moved_origin = ORIGIN + timedelta(days=shift)
    base = forecast(tokens, horizon=horizon)
    moved = forecast(tokens, horizon=horizon, origin=moved_origin)
    assert base.primary.outcome == moved.primary.outcome
    assert base.primary.reason_code == moved.primary.reason_code
    assert base.primary.model_id == moved.primary.model_id
    for a, b in ((base.primary, moved.primary), (base.baseline, moved.baseline)):
        if a is None or b is None or a.result is None or b.result is None:
            assert (a is None) == (b is None)
            continue
        assert [d.quantiles() for d in a.result.days] == [d.quantiles() for d in b.result.days]
        assert [d.mean for d in a.result.days] == [d.mean for d in b.result.days]
        assert [d.target_date + timedelta(days=shift) for d in a.result.days] == [
            d.target_date for d in b.result.days
        ]
        assert a.flags == b.flags


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(min_days=40), horizon=horizons)
def test_seasonal_anchors_are_usable_same_weekday_dates_never_after_the_origin(
    tokens: list[Any], horizon: int
) -> None:
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    if not SeasonalNaive().eligibility(view, profile, horizon, MCFG).eligible:
        return
    result = SeasonalNaive().forecast(view, profile, horizon, MCFG, CounterRandom(1))
    assert isinstance(result, ForecastResult)
    usable = {d for d, _ in view.usable()}
    for day in result.days:
        anchor = date.fromisoformat(day.derivation["anchor"])
        assert anchor in usable  # never a masked day
        assert anchor <= ORIGIN
        assert anchor.weekday() == day.target_date.weekday()  # never another weekday
        assert day.derivation["lag_days"] % 7 == 0
        assert (day.target_date - anchor).days == day.derivation["lag_days"]


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(min_days=40), horizon=st.integers(1, 14))
def test_every_residual_distribution_equals_an_independent_calendar_definition(
    tokens: list[Any], horizon: int
) -> None:
    """Re-derive each day's distribution from a date-to-value map and compare exactly."""
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    values = {d: v for d, v in view.usable()}
    for model in (SeasonalNaive(), Naive()):
        if not model.eligibility(view, profile, horizon, MCFG).eligible:
            continue
        result = model.forecast(view, profile, horizon, MCFG, CounterRandom(1))
        assert isinstance(result, ForecastResult)
        for day in result.days:
            anchor = date.fromisoformat(day.derivation["anchor"])
            lag = day.derivation["lag_days"]
            assert (day.target_date - anchor).days == lag  # the lag is the calendar distance
            expected: dict[Decimal, int] = {}
            for d in values:
                later = d + timedelta(days=lag)
                if later in values:
                    sample = max(Decimal(0), values[anchor] + values[later] - values[d])
                    expected[sample] = expected.get(sample, 0) + 1
            got = dict(zip(emp(day).values, emp(day).counts, strict=True))
            assert got == expected


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(min_days=30), horizon=st.integers(1, 14))
def test_naive_lag_is_the_calendar_distance_from_the_last_usable_day(
    tokens: list[Any], horizon: int
) -> None:
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    if not Naive().eligibility(view, profile, horizon, MCFG).eligible:
        return
    result = Naive().forecast(view, profile, horizon, MCFG, CounterRandom(1))
    assert isinstance(result, ForecastResult)
    assert profile.last_usable is not None
    gap = (ORIGIN - profile.last_usable).days
    assert [d.derivation["lag_days"] for d in result.days] == [
        h + gap for h in range(1, horizon + 1)
    ]


@given(tokens=gappy_weekly(min_days=40), h1=st.integers(1, 14), extra=st.integers(0, 14))
def test_a_longer_horizon_does_not_change_the_earlier_days(
    tokens: list[Any], h1: int, extra: int
) -> None:
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    h2 = h1 + extra
    for model in MODELS:
        if not (
            model.eligibility(view, profile, h1, MCFG).eligible
            and model.eligibility(view, profile, h2, MCFG).eligible
        ):
            continue
        short = model.forecast(view, profile, h1, MCFG, CounterRandom(1))
        long = model.forecast(view, profile, h2, MCFG, CounterRandom(1))
        assert isinstance(short, ForecastResult)
        assert isinstance(long, ForecastResult)
        assert short.days == long.days[:h1]


# ---------------------------------------------------------------- masked values
@pytest.mark.invariant("I-F8")
@given(
    tokens=gappy_weekly(), horizon=horizons, new_quantity=st.integers(0, 100_000), data=st.data()
)
def test_changing_the_sales_on_a_stockout_day_changes_no_forecast(
    tokens: list[Any], horizon: int, new_quantity: int, data: st.DataObject
) -> None:
    stockouts = [i for i, t in enumerate(tokens) if isinstance(t, tuple)]
    if not stockouts:
        return
    i = data.draw(st.sampled_from(stockouts))
    changed = list(tokens)
    changed[i] = ("c", new_quantity)
    assert forecast(tokens, horizon=horizon) == forecast(changed, horizon=horizon)


@pytest.mark.invariant("I-F1")
@given(
    tokens=gappy_weekly(min_days=20, max_days=60),
    later=st.integers(1, 6),
    junk=st.integers(0, 10_000),
)
def test_data_after_the_origin_cannot_enter_a_series_in_any_form(
    tokens: list[Any], later: int, junk: int
) -> None:
    """Pure-layer leakage guard (design 11.3, layer 1).

    The only ways post-origin information could reach a model are extra dated days and
    exposure evidence dated after the origin. Both are refused, so no model needs to be
    trusted to ignore them. The database-layer test (late batches, coverage, retractions)
    arrives with the preview service.
    """
    inputs = days_from_tokens(tokens)
    extra = [day_input(ORIGIN + timedelta(days=k), junk) for k in range(1, later + 1)]
    with pytest.raises(SeriesContractError, match="origin"):
        build_series(
            [*inputs, *extra],
            origin=ORIGIN,
            base_unit="each",
            is_discrete=True,
            exposure=evidence_before_window(),
            config=CFG,
        )
    future_evidence = ExposureEvidence(ORIGIN + timedelta(days=later), ExposureBasis.ALL_HISTORY)
    with pytest.raises(SeriesContractError, match="exposure evidence"):
        build_series(
            inputs,
            origin=ORIGIN,
            base_unit="each",
            is_discrete=True,
            exposure=future_evidence,
            config=CFG,
        )
