"""``tsb_empirical`` by hand and against its formulas (design 4.4.5; task 15). Synthetic data."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from typing import Any

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.families import ZeroInflatedEmpirical
from memreda.forecasting.domain.models.base import ForecastResult, validate_result
from memreda.forecasting.domain.models.tsb_empirical import (
    TsbEmpirical,
    occurrence_counts,
    size_distribution,
)
from memreda.forecasting.domain.series import profile_series
from tests.fixtures.synthetic.forecasting import ORIGIN, build

CFG = ForecastConfig()
MCFG = ModelConfig()
D = Decimal


def produced(tokens: list[Any], cfg: ModelConfig = MCFG, **kw: Any) -> ForecastResult:
    series = build(tokens, **kw)
    view, profile = series.view(), profile_series(series, CFG)
    model = TsbEmpirical()
    verdict = model.eligibility(view, profile, 7, cfg)
    assert verdict.eligible, verdict.reasons
    result = model.forecast(view, profile, 7, cfg, CounterRandom(1))
    assert isinstance(result, ForecastResult), result
    validate_result(result, origin=ORIGIN, horizon=7, is_discrete=view.is_discrete)
    return result


def daily(result: ForecastResult) -> ZeroInflatedEmpirical:
    d = result.days[0].distribution
    assert isinstance(d, ZeroInflatedEmpirical)
    assert all(day.distribution is d for day in result.days)  # one marginal for every day
    return d


def test_occurrence_and_sizes_by_hand() -> None:
    """14 days, oldest first: sales of 2 and 5 at offsets 13 and 6, 3 at the origin, other days
    claimed zeros. Offsets are calendar days before the origin."""
    tokens: list[Any] = ["z"] * 14
    tokens[0], tokens[7], tokens[13] = 2, 5, 3
    result = produced(tokens)
    k = Fraction(19, 20)
    s1 = k**13 + k**6 + 1
    s0 = sum((k**o for o in range(14) if o not in (0, 6, 13)), Fraction(0))
    expected_p = (Fraction(1, 2) + s1) / (1 + s1 + s0)
    d = daily(result)
    assert d.occurrence == expected_p
    # sizes by event rank: 3 (rank 0) weight 1, 5 weight 9/10, 2 weight 81/100
    assert d.sizes.values == (D(2), D(3), D(5))
    assert [Fraction(c, d.sizes.total) for c in d.sizes.counts] == [
        Fraction(81, 271),
        Fraction(100, 271),
        Fraction(90, 271),
    ]
    assert "few_demand_events" in result.flags  # 3 positive days < 10


def test_moments_and_quantiles_equal_sums_over_the_pmf() -> None:
    """E and Var of design 4.4.5 against the exact pmf; Q(u) is 0 up to 1 - p_tilde."""
    d = daily(produced([0, 4, 0, 0, 1, 0, 9, 0, 0, 4, 0, 2, 0, 0, 1, 0] * 2))
    p = d.occurrence
    pmf = {D(0): 1 - p} | {
        v: p * Fraction(c, d.sizes.total)
        for v, c in zip(d.sizes.values, d.sizes.counts, strict=True)
    }
    assert sum(pmf.values()) == 1
    mean = sum((Fraction(v) * w for v, w in pmf.items()), Fraction(0))
    second = sum((Fraction(v) ** 2 * w for v, w in pmf.items()), Fraction(0))
    assert d.mean_exact() == mean
    assert d.variance_exact() == second - mean * mean
    assert d.quantile(1 - p) == 0
    for u in (Fraction(1, 100), Fraction(1, 2), Fraction(9, 10), Fraction(99, 100)):
        q = d.quantile(u)
        assert d.cdf(q) >= u
        assert all(d.cdf(v) < u for v in pmf if v < q)


def test_masked_days_lower_the_occurrence_weight_by_calendar_distance() -> None:
    """Five missing days before the last 10 days push the older days five days further
    back: their discounted weight shrinks by (19/20)^5, so S1 + S0 shrinks as specified."""
    older, recent = [1, 0, 0, 2, 0, 0, 3, 0, 0, 1], [0, 2, 0, 0, 1, 0, 0, 4, 0, 0]
    k = Fraction(19, 20)
    plain = build(older + recent).view()
    gappy = build(older + ["m"] * 5 + recent).view()
    s1, s0 = occurrence_counts(plain, Fraction(1, 20))
    g1, g0 = occurrence_counts(gappy, Fraction(1, 20))
    recent_weight = sum((k**o for o in range(10)), Fraction(0))
    old_weight = s1 + s0 - recent_weight
    assert g1 + g0 == recent_weight + old_weight * k**5
    # and the sizes, weighted per sale event, do not see the gap at all
    assert size_distribution(plain, Fraction(1, 10), 50) == size_distribution(
        gappy, Fraction(1, 10), 50
    )


def test_without_gaps_and_with_a_negligible_prior_p_tilde_is_the_tsb_recursion() -> None:
    """p_t = p_(t-1) + alpha (I_t - p_(t-1)) from any start differs from the normalised
    weighted mean by at most (1 - alpha)^n, here 0.95^366 < 1e-8."""
    tokens = [1 if (i * 7) % 5 == 0 else "z" for i in range(366)]
    tiny = replace(MCFG, tsb_prior_a=Fraction(1, 10**12), tsb_prior_b=Fraction(1, 10**12))
    p_tilde = daily(produced(tokens, cfg=tiny)).occurrence
    alpha, p = 0.05, 0.5
    for token in tokens:
        p += alpha * ((1.0 if token == 1 else 0.0) - p)
    assert abs(float(p_tilde) - p) < 1e-8


def test_the_prior_pulls_a_rare_event_probability_up() -> None:
    """Design 4.4.5 scratch check: with rare sales the Beta(1/2, 1/2) prior adds a visible
    amount, which is why the prior is in the sensitivity report."""
    tokens = [1 if i % 10 == 0 else "z" for i in range(366)]
    tiny = replace(MCFG, tsb_prior_a=Fraction(1, 10**12), tsb_prior_b=Fraction(1, 10**12))
    assert daily(produced(tokens)).occurrence > daily(produced(tokens, cfg=tiny)).occurrence


def test_fewer_than_three_positive_days_is_ineligible() -> None:
    series = build([5, "z", "z", 2] + ["z"] * 20)
    view, profile = series.view(), profile_series(series, CFG)
    reasons = TsbEmpirical().eligibility(view, profile, 7, MCFG).reasons
    assert "too_few_positive_days" in reasons


def test_quantiles_are_whole_units_for_counts_and_observed_sizes_for_kilograms() -> None:
    counts = daily(produced([0, 3, 0, 7, 0, 0, 2] * 4))
    assert all(q == q.to_integral_value() for q in counts.quantiles())
    kg = [D("0.25"), 0, D("1.5"), 0, 0, D("0.75"), 0] * 4
    weights = daily(produced(kg, is_discrete=False, base_unit="kg"))
    assert set(weights.quantiles()) <= {D(0), D("0.25"), D("0.75"), D("1.5")}


def test_only_the_latest_k_sizes_are_kept() -> None:
    tokens = [100] * 10 + [1] * 50  # with K = 50 the old large sizes are dropped
    result = produced(tokens)
    assert daily(result).sizes.values == (D(1),)
    assert "size_support_limited" in result.flags
    assert "few_demand_events" not in result.flags
