"""Model-versus-baseline comparison and the seeded block bootstrap (I-E7, I-E8, I-E9).

All data is synthetic. Power controls: the harness must be able to say "no better" and
"better", not only "good" (design 11.6).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.random import CounterRandom
from memreda.evaluation.domain.bootstrap import (
    SeriesLossPath,
    block_length,
    bootstrap_comparison,
    draw_origin_indices,
    percentile_interval,
)
from memreda.evaluation.domain.compare import (
    FLAG_FEW_SERIES,
    REASON_NO_COMMON_TARGETS,
    REASON_ZERO_BASELINE_LOSS,
    Comparison,
    compare_models,
)
from memreda.evaluation.domain.metrics import (
    REASON_TOO_FEW_TARGETS,
    MetricBlock,
    ScoredTarget,
    metric_block,
)
from memreda.evaluation.domain.strata import Stratum
from memreda.forecasting.api import LEVELS

F = Fraction
START = date(2026, 1, 1)


def point(
    model: str,
    series: str,
    origin_index: int,
    step: int,
    actual: int,
    forecast: int,
    *,
    stratum: Stratum = Stratum.UNCENSORED_UNVERIFIED,
) -> ScoredTarget:
    origin = START + timedelta(days=7 * origin_index)
    return ScoredTarget(
        model_id=model,
        series_key=series,
        origin=origin,
        target_date=origin + timedelta(days=step),
        horizon_step=step,
        stratum=stratum,
        series_class="smooth",
        actual=F(actual),
        quantiles=(F(forecast),) * len(LEVELS),
        mean=F(forecast),
    )


def actual_of(series: int, origin_index: int, step: int) -> int:
    """A deterministic synthetic actual that varies by series, origin and step."""
    return (series * 7 + origin_index * 3 + step * 5) % 11 + 2


def population(
    model: str, *, offset: int, series: int = 4, origins: int = 4, steps: int = 7
) -> list[ScoredTarget]:
    """Forecasts equal to the actual shifted by a constant ``offset`` (0 means perfect)."""
    return [
        point(model, f"s{s}", o, h, actual_of(s, o, h), max(0, actual_of(s, o, h) + offset))
        for s in range(series)
        for o in range(origins)
        for h in range(1, steps + 1)
    ]


def compare(
    model: list[ScoredTarget],
    baseline: list[ScoredTarget],
    *,
    min_points: int = 1,
    resamples: int = 200,
    seed: int = 5,
) -> Comparison:
    return compare_models(
        model,
        baseline,
        model_id="m",
        baseline_id="b",
        horizon=7,
        spacing=7,
        rng=CounterRandom(seed),
        n_resamples=resamples,
        min_points=min_points,
    )


# ---------------------------------------------------------------- skill by hand
def test_skill_is_one_minus_the_pooled_loss_ratio() -> None:
    # model off by 1 everywhere, baseline off by 3: mean pinball is half the gap, so 1/2 vs 3/2
    model = [point("m", "s", 0, h, 10, 11) for h in range(1, 5)]
    baseline = [point("b", "s", 0, h, 10, 13) for h in range(1, 5)]
    result = compare(model, baseline)
    assert result.skill.value == F(2, 3)  # 1 - (4 * 1/2) / (4 * 3/2)
    assert result.geometric_ratio.value == pytest.approx(1 / 3)
    assert (result.n_common, result.n_model_scored, result.n_series) == (4, 4, 1)
    assert result.intersection_share == 1
    assert not result.withheld


def test_a_worse_model_has_negative_skill() -> None:
    model = [point("m", "s", 0, h, 10, 16) for h in range(1, 5)]
    baseline = [point("b", "s", 0, h, 10, 12) for h in range(1, 5)]
    assert compare(model, baseline).skill.value == F(1) - F(6, 2)  # 1 - 3 / 1


# ---------------------------------------------------------------- power controls (design 11.6)
def test_a_model_compared_with_itself_has_skill_exactly_zero() -> None:
    same = population("m", offset=2)
    twin = [
        point("b", t.series_key, (t.origin - START).days // 7, t.horizon_step,
              int(t.actual or 0), int(t.median))
        for t in same
    ]  # fmt: skip
    result = compare(same, twin)
    assert result.skill.value == 0  # exactly: the losses are exact rationals
    assert isinstance(result.skill.value, Fraction)
    assert result.geometric_ratio.value == 1.0
    assert result.skill_interval == (0.0, 0.0)


def test_a_clearly_better_model_has_positive_skill_and_an_interval_that_excludes_zero() -> None:
    perfect = population("m", offset=0)
    off_by_three = population("b", offset=3)
    result = compare(perfect, off_by_three, resamples=500)
    assert result.skill.value is not None
    assert result.skill.value > F(9, 10)
    assert result.skill_interval is not None
    assert result.skill_interval[0] > 0.5


def test_a_clearly_worse_model_is_flagged_by_an_interval_below_zero() -> None:
    result = compare(population("m", offset=4), population("b", offset=1), resamples=500)
    assert result.skill_interval is not None
    assert result.skill_interval[1] < 0


def test_a_too_narrow_forecaster_is_flagged_as_under_covering() -> None:
    """A forecast of zero spread claims certainty; it must show up as poor interval coverage."""
    actuals = [actual_of(s, o, h) for s in range(4) for o in range(4) for h in range(1, 8)]
    narrow = population("m", offset=2)  # every quantile identical: a degenerate 'interval'
    block = metric_block(narrow, min_points=1)
    assert isinstance(block, MetricBlock)
    assert block.n_targets == len(actuals)
    nominal_98 = block.coverage["98"].value
    assert nominal_98 is not None
    assert nominal_98 < F(98, 100) - F(1, 10)  # far below the 98% it claims
    # an honest wide forecast around the same centre covers nearly everything
    wide = [
        ScoredTarget(
            t.model_id, t.series_key, t.origin, t.target_date, t.horizon_step, t.stratum,
            t.series_class, t.actual,
            tuple(F(max(0, int(t.median) + d)) for d in (-12, -9, -6, -3, 0, 3, 6, 9, 12)),
            t.mean,
        )
        for t in narrow
    ]  # fmt: skip
    covered = metric_block(wide, min_points=1)
    assert isinstance(covered, MetricBlock)
    assert covered.coverage["98"].value == 1


# ---------------------------------------------------------------- undefined and withheld
def test_a_baseline_with_zero_loss_makes_skill_undefined_not_infinite() -> None:
    perfect_baseline = population("b", offset=0)
    other = population("m", offset=2)
    result = compare(other, perfect_baseline)
    assert result.skill.value is None
    assert result.skill.null_reason == REASON_ZERO_BASELINE_LOSS
    assert not result.withheld


def test_a_comparison_with_few_common_targets_is_withheld() -> None:
    result = compare(population("m", offset=1), population("b", offset=2), min_points=200)
    assert result.withheld
    assert result.skill.value is None
    assert result.skill.null_reason == REASON_TOO_FEW_TARGETS
    assert result.skill_interval is None
    assert result.n_resamples == 0
    assert result.as_dict()["withheld"] is True


def test_no_common_targets_is_reported_as_such() -> None:
    model = [point("m", "s", 0, 1, 5, 5)]
    baseline = [point("b", "s", 1, 1, 5, 5)]  # a different origin: nothing in common
    result = compare(model, baseline)
    assert result.withheld
    assert result.skill.null_reason == REASON_NO_COMMON_TARGETS
    assert result.n_common == 0
    assert result.intersection_share == 0


# ---------------------------------------------------------------- identical targets (I-E9)
@pytest.mark.invariant("I-E9")
def test_models_are_compared_only_on_targets_both_produced() -> None:
    both = population("m", offset=1, series=3, origins=3)
    extra = [point("m", "only_model", 0, h, 9, 12) for h in range(1, 8)]  # baseline has no forecast
    baseline = population("b", offset=2, series=3, origins=3)
    full = compare(both + extra, baseline)
    plain = compare(both, baseline)
    assert full.n_model_scored == len(both) + len(extra)
    assert full.n_common == len(both)  # the extra targets are not in the comparison
    assert full.intersection_share == F(len(both), len(both) + len(extra))
    assert full.skill.value == plain.skill.value  # extra model-only targets change nothing
    assert full.n_series == plain.n_series == 3


@pytest.mark.invariant("I-E9")
def test_disagreeing_actuals_for_the_same_target_are_a_defect() -> None:
    model = [point("m", "s", 0, 1, 5, 5)]
    baseline = [point("b", "s", 0, 1, 6, 5)]
    with pytest.raises(ValueError, match="same actual"):
        compare(model, baseline)
    other_stratum = [point("b", "s", 0, 1, 5, 5, stratum=Stratum.UNCENSORED_CONFIRMED)]
    with pytest.raises(ValueError, match="same actual"):
        compare(model, other_stratum)


def test_censored_and_missing_targets_never_enter_a_comparison() -> None:
    model = [
        point("m", "s", 0, 1, 5, 5),
        point("m", "s", 0, 2, 50, 5, stratum=Stratum.CENSORED),
    ]
    baseline = [
        point("b", "s", 0, 1, 5, 8),
        point("b", "s", 0, 2, 50, 5, stratum=Stratum.CENSORED),
    ]
    result = compare(model, baseline)
    assert result.n_common == 1
    assert result.n_model_scored == 1


def test_few_series_are_flagged_because_the_interval_is_unreliable() -> None:
    result = compare(population("m", offset=1, series=3), population("b", offset=2, series=3))
    assert FLAG_FEW_SERIES in result.flags
    many = compare(population("m", offset=1, series=12), population("b", offset=2, series=12))
    assert FLAG_FEW_SERIES not in many.flags


def test_the_comparison_serializes_to_plain_json() -> None:
    import json

    result = compare(population("m", offset=1), population("b", offset=2))
    text = json.dumps(result.as_dict(), allow_nan=False)
    assert '"skill"' in text
    assert result.as_dict()["n_common_targets"] == 112


# ---------------------------------------------------------------- the bootstrap
def test_block_length_is_the_overlap_of_neighbouring_origins() -> None:
    assert block_length(14, 7) == 2
    assert block_length(28, 7) == 4
    assert block_length(7, 7) == 1
    assert block_length(1, 7) == 1
    assert block_length(15, 7) == 3  # ceil(15 / 7)


@given(n=st.integers(1, 40), block=st.integers(1, 12), seed=st.integers(0, 2**40))
def test_resampled_origins_are_consecutive_blocks_of_the_right_total_length(
    n: int, block: int, seed: int
) -> None:
    indices, cursor = draw_origin_indices(n, block, CounterRandom(seed), 0)
    assert len(indices) == n
    assert all(0 <= i < n for i in indices)
    size = min(block, n)
    for start in range(0, n, size):  # inside each block, positions are consecutive
        chunk = indices[start : start + size]
        assert chunk == list(range(chunk[0], chunk[0] + len(chunk)))
    assert cursor == math.ceil(n / size)  # one draw per block


def test_a_block_as_long_as_the_series_returns_the_original_order() -> None:
    indices, _ = draw_origin_indices(6, 6, CounterRandom(1), 0)
    assert indices == [0, 1, 2, 3, 4, 5]
    assert draw_origin_indices(1, 9, CounterRandom(1), 0)[0] == [0]


def test_the_bootstrap_is_reproducible_and_depends_on_its_seed() -> None:
    paths = [
        SeriesLossPath.of(
            [1.0 + (s + o) % 3 for o in range(8)], [2.5 + (s * o) % 4 for o in range(8)]
        )
        for s in range(12)
    ]
    a = bootstrap_comparison(paths, horizon=14, spacing=7, rng=CounterRandom(3), n_resamples=300)
    b = bootstrap_comparison(paths, horizon=14, spacing=7, rng=CounterRandom(3), n_resamples=300)
    c = bootstrap_comparison(paths, horizon=14, spacing=7, rng=CounterRandom(4), n_resamples=300)
    assert a == b
    assert a.skill != c.skill
    assert a.block_length == 2
    assert a.skill is not None
    assert a.skill[0] < a.skill[1]


def test_the_bootstrap_interval_contains_the_observed_skill_for_a_clear_gap() -> None:
    model = [[0.6 + 0.2 * ((s * 5 + o) % 3) for o in range(8)] for s in range(20)]
    base = [[1.0 + 0.2 * ((s * 3 + o) % 3) for o in range(8)] for s in range(20)]
    observed = 1 - sum(map(sum, model)) / sum(map(sum, base))
    paths = [SeriesLossPath.of(m, b) for m, b in zip(model, base, strict=True)]
    result = bootstrap_comparison(
        paths, horizon=7, spacing=7, rng=CounterRandom(9), n_resamples=1000
    )
    assert result.skill is not None
    assert result.skill[0] < observed < result.skill[1]
    assert result.skill[0] > 0  # the model really is better
    assert result.geometric_ratio is not None
    assert result.geometric_ratio[1] < 1


def test_an_empty_bootstrap_is_a_defect_and_unequal_paths_are_rejected() -> None:
    with pytest.raises(ValueError, match="at least one series"):
        bootstrap_comparison([], horizon=7, spacing=7, rng=CounterRandom(1))
    with pytest.raises(ValueError, match="same, nonzero number"):
        SeriesLossPath.of([1.0], [1.0, 2.0])
    with pytest.raises(ValueError, match="same, nonzero number"):
        SeriesLossPath.of([], [])


def test_zero_baseline_resamples_are_counted_not_hidden() -> None:
    paths = [SeriesLossPath.of([1.0, 1.0], [0.0, 0.0])]
    result = bootstrap_comparison(paths, horizon=7, spacing=7, rng=CounterRandom(1), n_resamples=20)
    assert result.skill is None
    assert result.n_undefined_skill == 20
    assert result.n_undefined_ratio == 20


def test_percentile_interval_by_hand() -> None:
    assert percentile_interval([float(i) for i in range(1, 101)]) == (3.0, 98.0)
    assert percentile_interval([7.0]) == (7.0, 7.0)
    assert percentile_interval([]) is None
    assert percentile_interval([3.0, 1.0, 2.0]) == (1.0, 3.0)  # unsorted input is sorted first
