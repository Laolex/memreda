"""Metrics, strata, and the evidence header. Expected values are derived by hand in comments.

All data is synthetic.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.evaluation.domain.evidence import NOTICE_L_E1, EvidenceClass, class_a_header
from memreda.evaluation.domain.metrics import (
    HORIZON_BUCKETS,
    REASON_CLASS_NOT_APPLICABLE,
    REASON_TOO_FEW_PAIRS,
    REASON_ZERO_ACTUALS,
    REASON_ZERO_SCALE,
    Metric,
    MetricBlock,
    ScoredTarget,
    Withheld,
    absolute_error,
    group_report,
    horizon_bucket,
    interval_hit,
    mase_scale,
    mean_pinball,
    metric_block,
    pinball,
    ratio_metric,
    signed_error,
    wilson_interval,
)
from memreda.evaluation.domain.strata import (
    HEADLINE,
    Stratum,
    count_strata,
    stratum_of,
)
from memreda.forecasting.api import LEVELS, Censoring, InputStatus

F = Fraction
ORIGIN = date(2026, 1, 1)


def target(
    actual: int | Fraction | None,
    *,
    median: int | Fraction = 5,
    mean: int | Fraction | None = None,
    quantiles: tuple[int | Fraction, ...] | None = None,
    stratum: Stratum = Stratum.UNCENSORED_UNVERIFIED,
    series_key: str = "s",
    origin: date = ORIGIN,
    step: int = 1,
    model_id: str = "m",
    series_class: str = "smooth",
    scale: Fraction | None = None,
    scale_reason: str | None = None,
) -> ScoredTarget:
    grid = tuple(F(q) for q in quantiles) if quantiles else (F(median),) * len(LEVELS)
    return ScoredTarget(
        model_id=model_id,
        series_key=series_key,
        origin=origin,
        target_date=origin + timedelta(days=step),
        horizon_step=step,
        stratum=stratum,
        series_class=series_class,
        actual=None if actual is None else F(actual),
        quantiles=grid,
        mean=F(median if mean is None else mean),
        mase_scale=scale,
        mase_scale_reason=scale_reason,
    )


def block(targets: list[ScoredTarget]) -> MetricBlock:
    result = metric_block(targets, min_points=1)
    assert isinstance(result, MetricBlock)
    return result


# ---------------------------------------------------------------- pinball (I-E2)
def test_pinball_by_hand() -> None:
    nine_tenths = F(9, 10)
    assert pinball(nine_tenths, F(10), F(7)) == F(27, 10)  # under-forecast: 0.9 * 3
    assert pinball(nine_tenths, F(5), F(7)) == F(1, 5)  # over-forecast: (1 - 0.9) * 2
    assert pinball(F(1, 2), F(10), F(7)) == F(3, 2)  # the median level is half the absolute error
    assert pinball(F(1, 2), F(4), F(7)) == F(3, 2)


@pytest.mark.invariant("I-E2")
@given(
    level=st.fractions(min_value=F(1, 100), max_value=F(99, 100)),
    y=st.fractions(min_value=0, max_value=1000),
    q=st.fractions(min_value=0, max_value=1000),
)
def test_pinball_is_nonnegative_and_zero_only_for_a_perfect_quantile(
    level: Fraction, y: Fraction, q: Fraction
) -> None:
    loss = pinball(level, y, q)
    assert loss >= 0
    assert (loss == 0) == (y == q)


def test_mean_pinball_of_a_point_forecast_is_half_the_absolute_gap() -> None:
    # all nine quantiles equal 7, actual 10: sum of levels is 4.5, so (3 * 4.5) / 9 = 3/2
    assert mean_pinball(target(10, median=7)) == F(3, 2)
    assert mean_pinball(target(4, median=7)) == F(3, 2)
    assert mean_pinball(target(7, median=7)) == 0


def test_a_missing_actual_is_never_scored() -> None:
    gap = target(None, stratum=Stratum.MISSING)
    for score in (absolute_error, signed_error, mean_pinball):
        with pytest.raises(ValueError, match="never scored"):
            score(gap)
    with pytest.raises(ValueError, match="never scored"):
        interval_hit(gap, 3, 5)


def test_a_target_must_have_an_actual_exactly_when_it_is_not_missing() -> None:
    with pytest.raises(ValueError, match="exactly the missing"):
        target(None, stratum=Stratum.UNCENSORED_CONFIRMED)
    with pytest.raises(ValueError, match="exactly the missing"):
        target(3, stratum=Stratum.MISSING)
    with pytest.raises(ValueError, match="full quantile grid"):
        ScoredTarget("m", "s", ORIGIN, ORIGIN, 1, Stratum.CENSORED, "smooth", F(1), (F(1),), F(1))


# ---------------------------------------------------------------- MAE, WAPE, bias (I-E6, I-E7)
def three() -> list[ScoredTarget]:
    # actuals 10, 0, 5; medians (= means) 8, 1, 5: errors 2, 1, 0
    return [
        target(10, median=8, series_key="a"),
        target(0, median=1, series_key="b"),
        target(5, median=5, series_key="c"),
    ]


def test_mae_wape_and_bias_by_hand() -> None:
    b = block(three())
    assert b.mae.value == F(1)  # (2 + 1 + 0) / 3
    assert b.wape.value == F(1, 5)  # 3 / 15
    assert b.bias.value == F(-1, 3)  # means minus actuals: -2, +1, 0
    assert b.relative_bias.value == F(-1, 15)  # -1 / 15
    assert b.n_targets == 3


@pytest.mark.invariant("I-E6")
def test_a_zero_denominator_is_undefined_with_a_reason_never_zero() -> None:
    b = block([target(0, median=2), target(0, median=0)])
    for metric in (b.wape, b.relative_bias):
        assert metric.value is None
        assert metric.null_reason == REASON_ZERO_ACTUALS
    assert all(m.value is None and m.null_reason == REASON_ZERO_ACTUALS for m in b.wql.values())
    # quantities that do not divide are still defined
    assert b.mae.value == F(1)
    assert b.bias.value == F(1)
    assert b.as_dict()["wape"] == {"value": None, "null_reason": "zero_actuals", "n": 2}


@pytest.mark.invariant("I-E6")
def test_metric_value_and_reason_are_exclusive() -> None:
    with pytest.raises(ValueError, match="value or a null reason"):
        Metric(None)
    with pytest.raises(ValueError, match="value or a null reason"):
        Metric(F(1), "zero_actuals")
    assert ratio_metric(F(3), F(0), 7).null_reason == REASON_ZERO_ACTUALS
    assert ratio_metric(F(0), F(5), 7).value == 0  # a true zero numerator is a defined zero


@pytest.mark.invariant("I-E7")
def test_aggregates_are_ratios_of_sums_not_means_of_ratios() -> None:
    big = target(100, median=90, series_key="big")  # 10 / 100 = 10%
    small = target(1, median=0, series_key="small")  # 1 / 1 = 100%
    pooled = block([big, small]).wape.value
    assert pooled == F(11, 101)
    assert pooled != (F(1, 10) + F(1)) / 2  # the mean of the two ratios would be 55%


def test_a_target_group_with_too_few_targets_reports_counts_only() -> None:
    withheld = metric_block(three())  # default minimum is 200
    assert isinstance(withheld, Withheld)
    assert withheld.as_dict() == {
        "withheld": True,
        "n_targets": 3,
        "min_required": 200,
        "reason": "too_few_targets",
    }
    assert isinstance(metric_block(three(), min_points=3), MetricBlock)
    assert isinstance(metric_block(three(), min_points=4), Withheld)
    assert isinstance(metric_block([], min_points=0), Withheld)  # never a division by zero


# ---------------------------------------------------------------- coverage and reliability
GRID = tuple(range(1, 10))  # quantiles 1..9 at the nine levels


def test_interval_coverage_by_hand_with_inclusive_boundaries() -> None:
    # central intervals: 50% [4, 6], 80% [3, 7], 90% [2, 8], 98% [1, 9]
    actuals = [5, 4, 3, 2, 1, 0]
    b = block([target(a, quantiles=GRID, median=5) for a in actuals])
    assert b.coverage["50"].value == F(2, 6)  # 5 and 4 (the boundary counts)
    assert b.coverage["80"].value == F(3, 6)
    assert b.coverage["90"].value == F(4, 6)
    assert b.coverage["98"].value == F(5, 6)  # 0 lies outside every interval
    for metric in b.coverage.values():
        assert isinstance(metric.value, Fraction)
        assert 0 <= metric.value <= 1


def test_the_reliability_table_counts_actuals_at_or_below_each_quantile() -> None:
    b = block([target(a, quantiles=GRID, median=5) for a in [5, 4, 3, 2, 1, 0]])
    rows = {r.level: r for r in b.reliability}
    assert [r.hits for r in b.reliability] == [2, 3, 4, 5, 6, 6, 6, 6, 6]  # quantile i is i + 1
    assert rows["0.01"].rate == F(1, 3)
    assert rows["0.50"].nominal == F(1, 2)
    for row in b.reliability:
        assert row.n == 6
        assert 0.0 <= row.wilson_low <= float(row.rate) <= row.wilson_high <= 1.0


def test_wilson_interval_matches_published_values() -> None:
    low, high = wilson_interval(5, 10) or (0.0, 0.0)
    assert (round(low, 4), round(high, 4)) == (0.2366, 0.7634)
    low, high = wilson_interval(0, 10) or (1.0, 1.0)
    assert (round(low, 4), round(high, 4)) == (0.0, 0.2775)
    low, high = wilson_interval(10, 10) or (0.0, 0.0)
    assert (round(low, 4), round(high, 4)) == (0.7225, 1.0)
    assert wilson_interval(0, 0) is None


@given(n=st.integers(1, 2000), data=st.data())
def test_wilson_interval_contains_the_proportion_and_stays_in_zero_one(
    n: int, data: st.DataObject
) -> None:
    hits = data.draw(st.integers(0, n))
    interval = wilson_interval(hits, n)
    assert interval is not None
    low, high = interval
    assert 0.0 <= low <= hits / n + 1e-12
    assert hits / n - 1e-12 <= high <= 1.0


# ---------------------------------------------------------------- MASE
def lag_pairs(n: int, step: int) -> list[tuple[date, Decimal, Decimal]]:
    return [(ORIGIN + timedelta(days=i), Decimal(i), Decimal(i + step)) for i in range(n)]


def test_mase_scale_is_the_mean_absolute_lag_seven_difference() -> None:
    assert mase_scale(lag_pairs(14, 2), "smooth") == (F(2), None)
    assert mase_scale(lag_pairs(20, -3), "erratic") == (F(3), None)


@pytest.mark.invariant("I-E6")
def test_mase_scale_is_undefined_with_a_reason() -> None:
    assert mase_scale(lag_pairs(13, 2), "smooth") == (None, REASON_TOO_FEW_PAIRS)
    assert mase_scale(lag_pairs(14, 0), "smooth") == (None, REASON_ZERO_SCALE)
    for sparse_class in ("intermittent", "lumpy", "no_demand_observed", "unclassified"):
        assert mase_scale(lag_pairs(50, 2), sparse_class) == (None, REASON_CLASS_NOT_APPLICABLE)


def test_mase_averages_only_targets_with_a_defined_scale() -> None:
    ok = target(10, median=7, scale=F(2), series_class="smooth")  # |error| 3 / scale 2
    sparse = target(
        10, median=7, series_class="lumpy", scale=None, scale_reason=REASON_CLASS_NOT_APPLICABLE
    )
    assert block([ok, sparse]).mase.value == F(3, 2)
    assert block([ok, sparse]).mase.n == 1
    only_sparse = block([sparse, sparse]).mase
    assert (only_sparse.value, only_sparse.null_reason) == (None, REASON_CLASS_NOT_APPLICABLE)
    mixed = block(
        [sparse, target(1, series_class="smooth", scale=None, scale_reason=REASON_ZERO_SCALE)]
    ).mase
    assert (mixed.value, mixed.null_reason) == (None, "no_defined_scale")


def test_mase_ignores_a_scale_attached_to_a_sparse_class_by_mistake() -> None:
    wrong = target(10, median=7, series_class="intermittent", scale=F(2))
    assert block([wrong]).mase.value is None


# ---------------------------------------------------------------- strata (I-E3, I-E4, I-E10)
TABLE = [
    (InputStatus.MISSING, Censoring.NO_INVENTORY_EVIDENCE, Stratum.MISSING),
    (InputStatus.MISSING, Censoring.NO_STOCKOUT_OBSERVED, Stratum.MISSING),
    (InputStatus.MISSING, Censoring.POSSIBLY_CENSORED, Stratum.MISSING),  # unknown beats censored
    (InputStatus.OBSERVED, Censoring.POSSIBLY_CENSORED, Stratum.CENSORED),
    (InputStatus.OBSERVED_ZERO, Censoring.POSSIBLY_CENSORED, Stratum.CENSORED),
    (InputStatus.OBSERVED, Censoring.NO_STOCKOUT_OBSERVED, Stratum.UNCENSORED_CONFIRMED),
    (InputStatus.OBSERVED_ZERO, Censoring.NO_STOCKOUT_OBSERVED, Stratum.UNCENSORED_CONFIRMED),
    (InputStatus.OBSERVED, Censoring.NO_INVENTORY_EVIDENCE, Stratum.UNCENSORED_UNVERIFIED),
    (InputStatus.OBSERVED_ZERO, Censoring.NO_INVENTORY_EVIDENCE, Stratum.UNCENSORED_UNVERIFIED),
]


@pytest.mark.parametrize(("status", "censoring", "expected"), TABLE)
def test_every_status_and_censoring_combination_has_exactly_one_stratum(
    status: InputStatus, censoring: Censoring, expected: Stratum
) -> None:
    assert stratum_of(status, censoring) is expected


def test_the_table_covers_every_combination() -> None:
    assert len({(s, c) for s, c, _ in TABLE}) == len(InputStatus) * len(Censoring)


def test_only_the_two_uncensored_strata_are_headline() -> None:
    assert {Stratum.UNCENSORED_CONFIRMED, Stratum.UNCENSORED_UNVERIFIED} == HEADLINE
    assert Stratum.CENSORED not in HEADLINE
    assert Stratum.MISSING not in HEADLINE


@pytest.mark.invariant("I-E10")
@given(strata=st.lists(st.sampled_from(list(Stratum)), max_size=300))
def test_strata_counts_partition_the_targets(strata: list[Stratum]) -> None:
    counts = count_strata(strata)
    assert counts.total == len(strata)
    assert counts.headline == sum(1 for s in strata if s in HEADLINE)
    assert counts.uncensored_confirmed + counts.uncensored_unverified + counts.censored + (
        counts.missing
    ) == len(strata)


@pytest.mark.invariant("I-E3")
@pytest.mark.invariant("I-E4")
@pytest.mark.invariant("I-E10")
def test_the_group_report_excludes_missing_and_separates_censored() -> None:
    targets = [
        target(4, median=4, stratum=Stratum.UNCENSORED_CONFIRMED),
        target(6, median=4, stratum=Stratum.UNCENSORED_UNVERIFIED),
        target(None, stratum=Stratum.MISSING),
        target(None, stratum=Stratum.MISSING),
        target(9, median=1, stratum=Stratum.CENSORED),  # sales were a lower bound on demand
    ]
    report = group_report(targets, min_points=1)
    assert report.counts.as_dict() == {
        "uncensored_confirmed": 1,
        "uncensored_unverified": 1,
        "censored": 1,
        "missing": 2,
        "total": 5,
    }
    assert isinstance(report.headline, MetricBlock)
    assert report.headline.n_targets == 2  # missing and censored are not in the headline
    assert report.headline.mae.value == F(1)  # (0 + 2) / 2, the censored error of 8 is not mixed in
    assert isinstance(report.censored, MetricBlock)
    assert report.censored.mae.value == F(8)  # reported, but separately
    assert report.headline.wape.value == F(2, 10)
    json.dumps(report.as_dict(), allow_nan=False)


def test_a_missing_actual_is_not_a_zero_in_any_aggregate() -> None:
    with_gap = group_report(
        [target(4, median=4), target(None, stratum=Stratum.MISSING)], min_points=1
    )
    as_zero = group_report([target(4, median=4), target(0, median=4)], min_points=1)
    assert isinstance(with_gap.headline, MetricBlock)
    assert isinstance(as_zero.headline, MetricBlock)
    assert with_gap.headline.n_targets == 1
    assert as_zero.headline.n_targets == 2
    assert with_gap.headline.mae.value == 0
    assert as_zero.headline.mae.value == 2


# ---------------------------------------------------------------- horizon buckets
def test_horizon_buckets_cover_one_to_twenty_eight_without_overlap() -> None:
    assert [label for label, _, _ in HORIZON_BUCKETS] == ["1-3", "4-7", "8-14", "15-28"]
    seen = [horizon_bucket(h) for h in range(1, 29)]
    assert seen.count("1-3") == 3
    assert seen.count("4-7") == 4
    assert seen.count("8-14") == 7
    assert seen.count("15-28") == 14
    for bad in (0, 29, -1):
        with pytest.raises(ValueError, match=r"outside 1\.\.28"):
            horizon_bucket(bad)


# ---------------------------------------------------------------- evidence header (I-E11)
@pytest.mark.invariant("I-E11")
def test_class_a_is_labelled_optimistic_with_the_knowledge_time_notice() -> None:
    header = class_a_header()
    assert header.evidence_class is EvidenceClass.A_STATISTICAL_ROLLING_ORIGIN
    assert header.optimistic is True
    assert header.notice == NOTICE_L_E1
    assert header.as_dict() == {
        "evidence_class": "A_statistical_rolling_origin",
        "optimistic": True,
        "notice": {"code": "L-E1", "text": NOTICE_L_E1.text},
    }
    assert "optimistic" in NOTICE_L_E1.text
    assert "not an estimate of production error" in NOTICE_L_E1.text
    assert {c.value for c in EvidenceClass} == {
        "A_statistical_rolling_origin",
        "B_knowledge_time_replay",
        "C_prospective",
    }
