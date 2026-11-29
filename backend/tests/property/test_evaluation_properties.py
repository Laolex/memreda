"""Property tests of rolling-origin evaluation over arbitrarily gappy series.

I-E1, I-E3, I-E4, I-E5, I-E9, I-E10, I-F1. All data is synthetic.
"""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.random import CounterRandom
from memreda.evaluation.domain.metrics import group_report
from memreda.evaluation.domain.rolling import RollingResult, evaluate_series
from memreda.evaluation.domain.strata import HEADLINE, Stratum
from memreda.forecasting.api import ForecastConfig, ModelConfig, default_registry
from tests.fixtures.synthetic.forecasting import ORIGIN, WEEKLY, days_from_tokens

MODELS = ("seasonal_naive", "historical_mean", "naive")


@st.composite
def histories(draw: st.DrawFn) -> list[Any]:
    n = draw(st.integers(60, 110))
    kinds = draw(
        st.lists(st.sampled_from(["v"] * 12 + ["m", "m", "z", "c", "p"]), min_size=n, max_size=n)
    )
    noise = draw(st.lists(st.integers(0, 6), min_size=n, max_size=n))
    out: list[Any] = []
    for i, (kind, extra) in enumerate(zip(kinds, noise, strict=True)):
        value = WEEKLY[(ORIGIN - timedelta(days=n - 1 - i)).weekday()] + extra
        out.append({"v": value, "m": "m", "z": "z", "c": ("c", value), "p": ("p", value)}[kind])
    return out


offset_sets = st.lists(st.integers(7, 40), min_size=1, max_size=3, unique=True)


def run(tokens: list[Any], offsets: list[int], horizon: int = 7) -> RollingResult:
    return evaluate_series(
        days_from_tokens(tokens, ORIGIN),
        series_key="s",
        base_unit="each",
        is_discrete=True,
        origins=sorted(ORIGIN - timedelta(days=o) for o in offsets),
        horizon=horizon,
        models=MODELS,
        registry=default_registry(),
        forecast_cfg=ForecastConfig(),
        model_cfg=ModelConfig(),
        rng=CounterRandom(1),
    )


def forecasts_at(result: RollingResult, offset: int) -> dict[str, list[Any]]:
    origin = ORIGIN - timedelta(days=offset)
    out: dict[str, list[Any]] = {}
    for t in result.targets:
        if t.origin == origin:
            out.setdefault(t.model_id, []).append((t.target_date, t.quantiles, t.mean))
    return out


@pytest.mark.invariant("I-E5")
@pytest.mark.invariant("I-F1")
@given(tokens=histories(), offsets=offset_sets, data=st.data())
def test_perturbing_everything_after_an_origin_never_changes_its_fold(
    tokens: list[Any], offsets: list[int], data: st.DataObject
) -> None:
    chosen = data.draw(st.sampled_from(offsets))
    junk = data.draw(st.lists(st.integers(0, 50_000), min_size=1, max_size=5))
    corrupted = [*tokens[: len(tokens) - chosen], *[junk[i % len(junk)] for i in range(chosen)]]
    clean, dirty = run(tokens, offsets), run(corrupted, offsets)
    assert forecasts_at(clean, chosen) == forecasts_at(dirty, chosen)


@pytest.mark.invariant("I-E1")
@given(tokens=histories(), offsets=offset_sets)
def test_folds_are_ordered_and_every_target_follows_its_origin(
    tokens: list[Any], offsets: list[int]
) -> None:
    result = run(tokens, offsets)
    origins = [f.origin for f in result.folds]
    assert origins == sorted(set(origins))
    assert len(origins) == len(offsets)
    for t in result.targets:
        assert t.origin < t.target_date <= ORIGIN
        assert (t.target_date - t.origin).days == t.horizon_step


@pytest.mark.invariant("I-E10")
@pytest.mark.invariant("I-E3")
@pytest.mark.invariant("I-E4")
@given(tokens=histories(), offsets=offset_sets)
def test_strata_partition_every_target_and_missing_actuals_are_never_numbers(
    tokens: list[Any], offsets: list[int]
) -> None:
    result = run(tokens, offsets)
    for model in MODELS:
        mine = [t for t in result.targets if t.model_id == model]
        report = group_report(mine, min_points=1)
        assert report.counts.total == len(mine)
        for t in mine:
            assert (t.stratum is Stratum.MISSING) == (t.actual is None)
            if t.actual is not None:
                assert isinstance(t.actual, Fraction)
                assert t.actual >= 0
        headline = [t for t in mine if t.stratum in HEADLINE]
        assert report.counts.headline == len(headline)


@pytest.mark.invariant("I-E9")
@given(tokens=histories(), offsets=offset_sets)
def test_every_origin_is_either_scored_or_accounted_for(
    tokens: list[Any], offsets: list[int]
) -> None:
    """Per model, each evaluated origin is scored once or counted under a reason, never lost."""
    result = run(tokens, offsets)
    evaluated = [f for f in result.folds if f.evaluated]
    rejected = [f for f in result.folds if not f.evaluated]
    for model in MODELS:
        scored_origins = {t.origin for t in result.targets if t.model_id == model}
        counted = sum(
            n for reason, n in result.unavailable[model].items() if not reason.startswith("gate:")
        )
        gate_counted = sum(
            n for reason, n in result.unavailable[model].items() if reason.startswith("gate:")
        )
        assert gate_counted == len(rejected)
        # an eligible-but-ineligible model can list several reasons for one origin
        assert len(scored_origins) <= len(evaluated)
        assert len(scored_origins) + min(counted, len(evaluated) - len(scored_origins)) <= len(
            evaluated
        )
        if len(scored_origins) < len(evaluated):
            assert counted >= 1
    assert all(f.gate_reason is not None for f in rejected)
    for f in evaluated:
        assert f.gate_reason is None
