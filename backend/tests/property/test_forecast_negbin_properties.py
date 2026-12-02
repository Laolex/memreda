"""Property tests of ``negbin`` on arbitrary gappy series (task 14). All data is synthetic.

I-F7 (calendar-preserving: dense and sparse views agree; translating dates changes nothing),
I-F8 (sales on censored days are never used), I-F13 (valid output or a typed failure).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.models.base import ForecastResult, ModelFailure, validate_result
from memreda.forecasting.domain.models.negbin import NegBin
from memreda.forecasting.domain.series import profile_series
from tests.fixtures.synthetic.forecasting import ORIGIN, build
from tests.property.test_forecast_baseline_properties import gappy_weekly

CFG = ForecastConfig()
# Windows are tested with fixed seeds in test_forecast_windows.py; here they would cost
# 10,000 paths per Hypothesis example.
MCFG = ModelConfig(windows=False)
MODEL = NegBin()
FAILURES = {"heavy_tail_posterior", "degenerate_level", "numeric_range", "numeric_error"}
horizons = st.integers(1, 14)


def outcome(tokens: list[Any], horizon: int, origin: Any = ORIGIN) -> Any:
    series = build(tokens, origin=origin)
    view, profile = series.view(), profile_series(series, CFG)
    if not MODEL.eligibility(view, profile, horizon, MCFG).eligible:
        return None
    return MODEL.forecast(view, profile, horizon, MCFG, CounterRandom(2))


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(min_days=40), horizon=horizons)
def test_negbin_is_identical_on_dense_and_sparse_representations(
    tokens: list[Any], horizon: int
) -> None:
    series = build(tokens)
    profile = profile_series(series, CFG)
    dense, sparse = series.view(), series.sparse_view()
    assert MODEL.eligibility(dense, profile, horizon, MCFG) == MODEL.eligibility(
        sparse, profile, horizon, MCFG
    )
    if MODEL.eligibility(dense, profile, horizon, MCFG).eligible:
        rng = CounterRandom(3)
        assert MODEL.forecast(dense, profile, horizon, MCFG, rng) == MODEL.forecast(
            sparse, profile, horizon, MCFG, rng
        )


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(min_days=40), horizon=horizons, shift=st.integers(1, 900))
def test_translating_every_date_leaves_every_quantile_unchanged(
    tokens: list[Any], horizon: int, shift: int
) -> None:
    """A shift that is not a multiple of 7 relabels the weekday groups; each target day still
    uses the group of days that share its weekday, so nothing numerical may move."""
    base = outcome(tokens, horizon)
    moved = outcome(tokens, horizon, origin=ORIGIN + timedelta(days=shift))
    assert type(base) is type(moved)
    if isinstance(base, ForecastResult):
        assert isinstance(moved, ForecastResult)
        assert [d.quantiles() for d in base.days] == [d.quantiles() for d in moved.days]
        assert base.params == moved.params
        assert base.flags == moved.flags
    elif isinstance(base, ModelFailure):
        assert isinstance(moved, ModelFailure)
        assert base.code == moved.code


@pytest.mark.invariant("I-F8")
@given(tokens=gappy_weekly(min_days=40), horizon=horizons, bump=st.integers(1, 500))
def test_changing_sales_on_censored_days_changes_nothing(
    tokens: list[Any], horizon: int, bump: int
) -> None:
    changed = [("c", t[1] + bump) if isinstance(t, tuple) and t[0] == "c" else t for t in tokens]
    assert outcome(tokens, horizon) == outcome(changed, horizon)


@st.composite
def awkward(draw: st.DrawFn) -> list[Any]:
    """Low volume, huge spikes, constant runs, a single positive among zeros, gaps."""
    n = draw(st.integers(28, 120))
    kind = draw(st.sampled_from(["low", "spiky", "constant", "single", "mixed"]))
    if kind == "constant":
        return [draw(st.integers(1, 50))] * n
    if kind == "single":
        tokens: list[Any] = ["z"] * n
        tokens[draw(st.integers(0, n - 1))] = draw(st.integers(1, 1000))
        return tokens
    values = {
        "low": st.sampled_from([0, 0, 0, 0, 1, 1, 2]),
        "spiky": st.sampled_from([0] * 8 + [1, 500, 10_000]),
        "mixed": st.one_of(st.integers(0, 30), st.just("m"), st.just("z")),
    }[kind]
    return draw(st.lists(values, min_size=n, max_size=n))


@pytest.mark.invariant("I-F13")
@given(tokens=awkward(), horizon=horizons)
def test_awkward_inputs_give_a_valid_forecast_or_a_typed_failure_never_nan(
    tokens: list[Any], horizon: int
) -> None:
    result = outcome(tokens, horizon)
    if result is None:
        return
    if isinstance(result, ModelFailure):
        assert result.code in FAILURES, result
        return
    validate_result(result, origin=ORIGIN, horizon=horizon, is_discrete=True)
    for day in result.days:
        assert all(q.is_finite() for q in day.quantiles())
        assert day.mean.is_finite()


WITH_WINDOWS = ModelConfig()


@pytest.mark.invariant("I-F13")
@pytest.mark.invariant("I-F19")
@settings(max_examples=20)
@given(tokens=awkward(), horizon=st.integers(1, 7))
def test_awkward_inputs_with_windows_give_valid_windows_or_a_typed_failure(
    tokens: list[Any], horizon: int
) -> None:
    """Windows on (10,000 paths), so only 20 examples; validate_result checks the windows."""
    series = build(tokens)
    view, profile = series.view(), profile_series(series, CFG)
    if not MODEL.eligibility(view, profile, horizon, WITH_WINDOWS).eligible:
        return
    result = MODEL.forecast(view, profile, horizon, WITH_WINDOWS, CounterRandom(2))
    if isinstance(result, ModelFailure):
        assert result.code in FAILURES, result
        return
    validate_result(result, origin=ORIGIN, horizon=horizon, is_discrete=True)
    assert result.windows is not None
