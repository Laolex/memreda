"""Harness power controls and proper scoring (oracle-forecasting task 11; I-E2, I-E8).

The evaluation harness must be able to say "no better", "better" and "too narrow", and must not
call two equally good models different more often than its stated rate. All data is synthetic
(tests/fixtures/synthetic/evaluation.py), drawn from fixed seeds.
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
from memreda.evaluation.domain.compare import compare_models
from memreda.evaluation.domain.metrics import (
    VERDICT_UNDER,
    MetricBlock,
    ScoredTarget,
    mean_pinball,
    metric_block,
    pinball,
)
from memreda.evaluation.domain.strata import Stratum
from memreda.forecasting.api import LEVELS, Empirical
from tests.fixtures.synthetic.evaluation import (
    CENTRED,
    SYMMETRIC_PMF,
    sample,
    symmetric_actuals,
    targets_for,
)

SERIES, ORIGINS, HORIZON, SPACING = 12, 8, 14, 7


def true_quantiles(pmf: tuple[tuple[int, Fraction], ...]) -> tuple[int, ...]:
    """Type-1 quantiles of a discrete pmf at the nine grid levels, via the shipped family."""
    denominator = math.lcm(*(p.denominator for _, p in pmf))
    dist = Empirical(tuple(Decimal(v) for v, _ in pmf), tuple(int(p * denominator) for _, p in pmf))
    return tuple(int(q) for q in dist.quantiles())


TRUE = true_quantiles(SYMMETRIC_PMF)


def iid_targets(model: str, quantiles: tuple[int, ...], n: int, seed: int) -> list[ScoredTarget]:
    draws = CounterRandom(seed).uniforms(0, n)
    q = tuple(Fraction(v) for v in quantiles)
    day0 = date(2026, 1, 1)
    return [
        ScoredTarget(
            model, f"s{i}", day0, day0 + timedelta(days=1), 1, Stratum.UNCENSORED_UNVERIFIED,
            "smooth", Fraction(sample(SYMMETRIC_PMF, u)), q, q[4],
        )
        for i, u in enumerate(draws)
    ]  # fmt: skip


# ---------------------------------------------------------------- proper scoring (I-E8)
pmfs = st.lists(st.integers(1, 20), min_size=1, max_size=12).map(
    lambda weights: tuple((value, Fraction(w, sum(weights))) for value, w in enumerate(weights))
)


@pytest.mark.invariant("I-E8")
@given(pmf=pmfs)
def test_the_true_quantile_minimises_expected_pinball_loss_exactly(
    pmf: tuple[tuple[int, Fraction], ...],
) -> None:
    """Exact, with no tolerance: for each grid level the quantile the system computes has the
    smallest expected pinball loss of every whole-number forecast near the support."""
    quantiles = true_quantiles(pmf)
    top = pmf[-1][0]
    for level, q_star in zip(LEVELS, quantiles, strict=True):

        def expected(q: int, level: Fraction = level) -> Fraction:
            return sum((p * pinball(level, Fraction(y), Fraction(q)) for y, p in pmf), Fraction(0))

        best = expected(q_star)
        assert all(best <= expected(q) for q in range(-3, top + 4))


@pytest.mark.invariant("I-E8")
def test_through_the_harness_the_true_distribution_scores_best_on_sampled_data() -> None:
    """Monte Carlo version on 4,000 sampled actuals. Tolerance: three standard errors of the
    per-target loss difference, so a harness that ranked these the wrong way round would fail."""
    n = 4000
    truth = iid_targets("true", TRUE, n, seed=11)
    for name, wrong in (
        ("shifted up", tuple(q + 1 for q in TRUE)),
        ("shifted down", tuple(q - 1 for q in TRUE)),
        ("too narrow", (5,) * 9),
        ("too wide", (0, 0, 1, 2, 5, 8, 9, 10, 10)),
    ):
        other = iid_targets("other", wrong, n, seed=11)  # the same actuals
        diffs = [
            float(mean_pinball(a) - mean_pinball(b)) for a, b in zip(truth, other, strict=True)
        ]
        mean = sum(diffs) / n
        sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1))
        assert mean < 3 * sd / math.sqrt(n), name
        assert mean < 0, name  # strictly better here, not merely within noise


# ---------------------------------------------------------------- calibration verdicts
def test_a_forecaster_that_claims_certainty_is_flagged_under_covering() -> None:
    block = metric_block(iid_targets("narrow", (5,) * 9, 600, seed=3), min_points=1)
    assert isinstance(block, MetricBlock)
    assert set(block.flags) == {f"{VERDICT_UNDER}:{n}" for n in ("50", "80", "90", "98")}
    assert all(row.wilson_high < int(row.nominal) / 100 for row in block.calibration)


@pytest.mark.parametrize("seed", range(10))
def test_the_true_discrete_quantiles_are_never_flagged_under_covering(seed: int) -> None:
    """For whole units the central interval of the true quantiles covers at least its nominal
    level (a discrete quantile includes its whole step), so 'under_covering' would be a false
    alarm. Over-coverage is expected and reported, never flagged as a defect (R15.8)."""
    block = metric_block(iid_targets("true", TRUE, 400, seed=seed), min_points=1)
    assert isinstance(block, MetricBlock)
    assert block.flags == ()
    assert {row.verdict for row in block.calibration} <= {"consistent", "over_covering"}


# ---------------------------------------------------------------- noise and power controls
def overlapping(
    model: str, quantiles: tuple[int, ...] | list[int], actuals: dict[tuple[int, int], int]
) -> list[ScoredTarget]:
    return targets_for(
        model,
        list(quantiles),
        actuals,
        series=SERIES,
        origins=ORIGINS,
        horizon=HORIZON,
        spacing=SPACING,
    )


def significant(
    model: list[ScoredTarget], baseline: list[ScoredTarget], seed: int
) -> tuple[bool, float]:
    c = compare_models(
        model, baseline, model_id="m", baseline_id="b", horizon=HORIZON, spacing=SPACING,
        rng=CounterRandom(1000 + seed), n_resamples=400, min_points=1,
    )  # fmt: skip
    assert c.skill_interval is not None
    low, high = c.skill_interval
    return (low > 0 or high < 0), low


def test_two_equally_good_models_are_rarely_called_different() -> None:
    """Null control. Forecasts mirror each other around a symmetric distribution, so their
    expected loss is equal; any 'significant' result is a false alarm. On 200 datasets this
    harness measured 3.5% (7/200) against a nominal 5% (task 11 notes). The test uses 40 fixed
    seeds and fails at 7 or more: a harness at the nominal 5% reaches that with probability
    0.34%, one at 20% with probability 71% (binomial tails)."""
    up = [q + 1 for q in CENTRED]
    down = [q - 1 for q in CENTRED]
    false_alarms = 0
    for seed in range(40):
        actuals = symmetric_actuals(seed, series=SERIES, days=SPACING * ORIGINS + HORIZON)
        hit, _ = significant(overlapping("m", up, actuals), overlapping("b", down, actuals), seed)
        false_alarms += hit
    assert false_alarms < 7


def test_a_clearly_better_model_is_found_better() -> None:
    """Power control: the centred forecaster against one shifted by 2 is found better, with an
    interval above zero, on nearly every dataset."""
    shifted = [q + 2 for q in CENTRED]
    found = 0
    for seed in range(20):
        actuals = symmetric_actuals(seed, series=SERIES, days=SPACING * ORIGINS + HORIZON)
        hit, low = significant(
            overlapping("m", CENTRED, actuals), overlapping("b", shifted, actuals), seed
        )
        found += hit and low > 0
    assert found >= 18
