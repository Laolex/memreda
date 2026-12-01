"""The fast paths equal the plain definitions they replaced (found by profiling a preview).

Each optimisation here is tested against an independent, straightforward implementation, so a
speed-up can never change an answer. All data is synthetic.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal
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
from memreda.evaluation.domain.metrics import (
    ScoredTarget,
    mean_pinball,
    pinball,
    pinball_by_level,
)
from memreda.evaluation.domain.strata import Stratum
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.models.residual import LagCache, anchored_distribution
from memreda.forecasting.domain.quantiles import LEVELS

F = Fraction
D = Decimal


# ---------------------------------------------------------------- Empirical
def reference_quantile(
    values: tuple[Decimal, ...], counts: tuple[int, ...], level: Fraction
) -> Decimal:
    """The original definition: the first value whose cumulative count reaches the level."""
    total = sum(counts)
    cumulative = 0
    for value, count in zip(values, counts, strict=True):
        cumulative += count
        if cumulative * level.denominator >= level.numerator * total:
            return value
    return values[-1]


def reference_mean(values: tuple[Decimal, ...], counts: tuple[int, ...]) -> Fraction:
    weighted = sum((Fraction(v) * c for v, c in zip(values, counts, strict=True)), Fraction(0))
    return weighted / sum(counts)


decimals = st.decimals(
    min_value=0, max_value=10**6, places=6, allow_nan=False, allow_infinity=False
)


@st.composite
def empiricals(draw: st.DrawFn) -> Empirical:
    values = sorted(set(draw(st.lists(decimals, min_size=1, max_size=40))))
    counts = [draw(st.integers(1, 50)) for _ in values]
    return Empirical(tuple(values), tuple(counts))


@given(d=empiricals(), level=st.fractions(min_value=F(1, 1000), max_value=1))
def test_bisect_quantile_equals_the_plain_cumulative_scan(d: Empirical, level: Fraction) -> None:
    assert d.quantile(level) == reference_quantile(d.values, d.counts, level)


@given(d=empiricals())
def test_the_cached_grid_and_mean_equal_a_fresh_computation(d: Empirical) -> None:
    assert d.quantiles() == tuple(reference_quantile(d.values, d.counts, p) for p in LEVELS)
    assert d.mean_exact() == reference_mean(d.values, d.counts)
    assert d.quantiles() is d.quantiles()  # computed once, not on every read


def test_quantile_boundaries_are_inclusive_and_exact() -> None:
    d = Empirical((D(0), D(2), D(5)), (1, 2, 1))  # cumulative 1, 3, 4 of 4
    assert d.quantile(F(1, 4)) == 0  # F(0) = 1/4 reaches the level exactly
    assert d.quantile(F(1, 4) + F(1, 10**9)) == 2
    assert d.quantile(F(3, 4)) == 2
    assert d.quantile(F(1)) == 5


def test_a_value_with_more_than_six_decimals_still_gets_an_exact_mean() -> None:
    d = Empirical((D("0.0000001"), D("1")), (1, 1))  # outside the six-decimal contract
    assert d.mean_exact() == (F(1, 10**7) + 1) / 2


def test_equality_and_hash_ignore_the_cached_fields() -> None:
    a = Empirical((D(1), D(2)), (1, 3))
    b = Empirical((D(1), D(2)), (1, 3))
    assert a == b
    assert hash(a) == hash(b)
    assert a != Empirical((D(1), D(2)), (1, 4))


# ---------------------------------------------------------------- cached pinball losses
def make_target(actual: Fraction, quantiles: tuple[Fraction, ...]) -> ScoredTarget:
    origin = date(2026, 1, 1)
    return ScoredTarget(
        "m", "s", origin, origin + timedelta(days=1), 1, Stratum.UNCENSORED_UNVERIFIED, "smooth",
        actual, quantiles, F(0),
    )  # fmt: skip


micro = st.fractions(min_value=0, max_value=10**5).map(lambda f: F(round(f * 10**6), 10**6))
odd = st.fractions(min_value=0, max_value=100, max_denominator=997)  # not a multiple of 1/10**6


@given(actual=micro, quantiles=st.lists(micro, min_size=9, max_size=9))
def test_cached_losses_equal_the_exact_definition_for_six_decimal_values(
    actual: Fraction, quantiles: list[Fraction]
) -> None:
    target = make_target(actual, tuple(quantiles))
    expected = tuple(pinball(p, actual, q) for p, q in zip(LEVELS, quantiles, strict=True))
    assert pinball_by_level(target) == expected
    assert mean_pinball(target) == sum(expected, F(0)) / 9


@given(actual=odd, quantiles=st.lists(odd, min_size=9, max_size=9))
def test_values_that_are_not_millionths_use_the_exact_fallback(
    actual: Fraction, quantiles: list[Fraction]
) -> None:
    target = make_target(actual, tuple(quantiles))
    expected = tuple(pinball(p, actual, q) for p, q in zip(LEVELS, quantiles, strict=True))
    assert pinball_by_level(target) == expected


def test_a_missing_actual_has_no_cached_loss_and_is_still_refused() -> None:
    origin = date(2026, 1, 1)
    gap = ScoredTarget(
        "m", "s", origin, origin + timedelta(days=1), 1, Stratum.MISSING, "smooth",
        None, (F(1),) * 9, F(1),
    )  # fmt: skip
    for fn in (pinball_by_level, mean_pinball):
        with pytest.raises(ValueError, match="never scored"):
            fn(gap)


# ---------------------------------------------------------------- the bootstrap
def reference_bootstrap(
    paths: list[SeriesLossPath], horizon: int, spacing: int, rng: CounterRandom, n: int
) -> tuple[tuple[float, float] | None, tuple[float, float] | None, int, int]:
    """The straightforward definition: one stream read per draw, no prefetching."""
    block = block_length(horizon, spacing)
    skills: list[float] = []
    ratios: list[float] = []
    for r in range(n):
        stream = rng.spawn("boot", r)
        cursor = 0
        total_model = total_base = 0.0
        logs: list[float] = []
        for _ in range(len(paths)):
            pick = int(stream.uniform(cursor) * len(paths))
            path = paths[min(pick, len(paths) - 1)]
            cursor += 1
            indices, cursor = draw_origin_indices(path.n_origins, block, stream, cursor)
            series_model = sum(path.model[k] for k in indices)
            series_base = sum(path.baseline[k] for k in indices)
            total_model += series_model
            total_base += series_base
            if series_model > 0 and series_base > 0:
                logs.append(math.log(series_model / series_base))
        if total_base > 0:
            skills.append(1.0 - total_model / total_base)
        if logs:
            ratios.append(math.exp(math.fsum(logs) / len(logs)))
    return (
        percentile_interval(skills),
        percentile_interval(ratios),
        n - len(skills),
        n - len(ratios),
    )


# Real losses are 0 or at least ~1e-9 (6-decimal quantities, q9 levels); see SeriesLossPath.
# Subnormal floats such as 5e-324 are outside that domain and make log or exp overflow.
loss = st.one_of(st.just(0.0), st.floats(min_value=1e-9, max_value=20.0))


@st.composite
def loss_paths(draw: st.DrawFn) -> list[SeriesLossPath]:
    series = draw(st.integers(1, 8))
    out = []
    for _ in range(series):
        n = draw(st.integers(1, 9))
        out.append(
            SeriesLossPath.of(
                draw(st.lists(loss, min_size=n, max_size=n)),
                draw(st.lists(loss, min_size=n, max_size=n)),
            )
        )
    return out


@given(
    paths=loss_paths(),
    horizon=st.integers(1, 28),
    spacing=st.integers(1, 14),
    seed=st.integers(0, 2**40),
)
def test_the_prefetching_bootstrap_equals_the_one_draw_at_a_time_definition(
    paths: list[SeriesLossPath], horizon: int, spacing: int, seed: int
) -> None:
    fast = bootstrap_comparison(
        paths, horizon=horizon, spacing=spacing, rng=CounterRandom(seed), n_resamples=25
    )
    skill, ratio, undefined_skill, undefined_ratio = reference_bootstrap(
        paths, horizon, spacing, CounterRandom(seed), 25
    )
    assert fast.skill == skill
    assert fast.geometric_ratio == ratio
    assert (fast.n_undefined_skill, fast.n_undefined_ratio) == (undefined_skill, undefined_ratio)


# ---------------------------------------------------------------- grouped residuals
@st.composite
def gappy(draw: st.DrawFn) -> list[object]:
    n = draw(st.integers(10, 70))
    return [
        draw(
            st.one_of(
                st.integers(0, 30),
                st.just("m"),
                st.just("z"),
                st.tuples(st.just("c"), st.integers(0, 30)),
            )
        )
        for _ in range(n)
    ]


@given(tokens=gappy(), lag=st.integers(1, 21), data=st.data())
def test_grouped_residual_distributions_equal_the_sample_by_sample_definition(
    tokens: list[object], lag: int, data: st.DataObject
) -> None:
    from tests.fixtures.synthetic.forecasting import build

    view = build(tokens).view()
    usable = list(view.usable())
    if not usable:
        return
    anchor, base = data.draw(st.sampled_from(usable))
    reference = [
        max(Decimal(0), base + (later - earlier)) for _, earlier, later in view.lag_pairs(lag)
    ]
    cache = LagCache(view)
    assert cache.n_pairs(lag) == len(reference)
    assert sorted(cache.residuals(lag)) == sorted(
        later - earlier for _, earlier, later in view.lag_pairs(lag)
    )
    if not reference:
        return
    assert anchored_distribution(view, cache, anchor, lag) == Empirical.from_samples(reference)


def test_residuals_are_computed_once_per_lag_and_shared_by_every_reader() -> None:
    from tests.fixtures.synthetic.forecasting import build

    view = build([3, 5, 2, 8, 1, 4, 6, 7, 2, 9] * 3).view()
    first = LagCache(view).counts(7)
    second = LagCache(view).counts(7)  # a new cache over the same view reads the memo
    assert first is second
    assert view.lag_pairs(7) == view.lag_pairs(7)
    pairs = view.lag_pairs(7)
    pairs.clear()  # a caller cannot corrupt the cached pairs
    assert view.lag_pairs(7)
