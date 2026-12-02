"""Property tests of ``tsb_empirical`` on arbitrary gappy series (task 15). All data is synthetic.

I-F7 (dense and sparse views agree; translating dates changes nothing; masked days never move
sizes), I-F8 (censored sales are never used), I-F9 (whole units for counts), I-F13 (totality).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.models.base import ForecastResult, ModelFailure, validate_result
from memreda.forecasting.domain.models.tsb_empirical import TsbEmpirical, size_distribution
from memreda.forecasting.domain.series import profile_series
from tests.fixtures.synthetic.forecasting import ORIGIN, build
from tests.property.test_forecast_baseline_properties import gappy_weekly
from tests.property.test_forecast_negbin_properties import awkward

CFG = ForecastConfig()
# Windows are tested with fixed seeds in test_forecast_windows.py; here they would cost
# 10,000 paths per Hypothesis example.
MCFG = ModelConfig(windows=False)
MODEL = TsbEmpirical()
horizons = st.integers(1, 14)


def outcome(tokens: list[Any], horizon: int, origin: Any = ORIGIN) -> Any:
    series = build(tokens, origin=origin)
    view, profile = series.view(), profile_series(series, CFG)
    if not MODEL.eligibility(view, profile, horizon, MCFG).eligible:
        return None
    return MODEL.forecast(view, profile, horizon, MCFG, CounterRandom(2))


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(), horizon=horizons)
def test_tsb_is_identical_on_dense_and_sparse_representations(
    tokens: list[Any], horizon: int
) -> None:
    series = build(tokens)
    profile = profile_series(series, CFG)
    dense, sparse = series.view(), series.sparse_view()
    verdict = MODEL.eligibility(dense, profile, horizon, MCFG)
    assert verdict == MODEL.eligibility(sparse, profile, horizon, MCFG)
    if verdict.eligible:
        rng = CounterRandom(3)
        assert MODEL.forecast(dense, profile, horizon, MCFG, rng) == MODEL.forecast(
            sparse, profile, horizon, MCFG, rng
        )


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(), horizon=horizons, shift=st.integers(1, 900))
def test_translating_every_date_changes_nothing(
    tokens: list[Any], horizon: int, shift: int
) -> None:
    base = outcome(tokens, horizon)
    moved = outcome(tokens, horizon, origin=ORIGIN + timedelta(days=shift))
    if isinstance(base, ForecastResult):
        assert isinstance(moved, ForecastResult)
        assert [d.distribution for d in base.days] == [d.distribution for d in moved.days]
        assert (base.params, base.flags) == (moved.params, moved.flags)
    else:
        assert base == moved


@pytest.mark.invariant("I-F7")
@given(tokens=gappy_weekly(), at=st.integers(0, 200), gap=st.integers(1, 30))
def test_inserting_masked_days_never_changes_the_sizes(
    tokens: list[Any], at: int, gap: int
) -> None:
    """Sizes are weighted per sale event, so a gap anywhere leaves G_tilde exactly as it was."""
    at = min(at, len(tokens))
    gappy = tokens[:at] + ["m"] * gap + tokens[at:]
    plain_view, gappy_view = build(tokens).view(), build(gappy).view()
    assert size_distribution(plain_view, MCFG.tsb_beta, MCFG.tsb_max_sizes) == size_distribution(
        gappy_view, MCFG.tsb_beta, MCFG.tsb_max_sizes
    )


@pytest.mark.invariant("I-F8")
@given(tokens=gappy_weekly(), horizon=horizons, bump=st.integers(1, 500))
def test_changing_sales_on_censored_days_changes_nothing(
    tokens: list[Any], horizon: int, bump: int
) -> None:
    changed = [("c", t[1] + bump) if isinstance(t, tuple) and t[0] == "c" else t for t in tokens]
    assert outcome(tokens, horizon) == outcome(changed, horizon)


@pytest.mark.invariant("I-F9")
@pytest.mark.invariant("I-F13")
@given(tokens=st.one_of(awkward(), gappy_weekly()), horizon=horizons)
def test_any_input_gives_a_valid_whole_unit_forecast_or_a_typed_failure(
    tokens: list[Any], horizon: int
) -> None:
    result = outcome(tokens, horizon)
    if result is None:
        return
    if isinstance(result, ModelFailure):
        assert result.code in {"degenerate_level", "numeric_error"}, result
        return
    validate_result(result, origin=ORIGIN, horizon=horizon, is_discrete=True)
    for day in result.days:
        assert all(q == q.to_integral_value() for q in day.quantiles())
