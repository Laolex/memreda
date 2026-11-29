"""The class A report: structure, labelling, availability, and what it refuses to claim.

All data is synthetic.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from memreda.core.random import CounterRandom
from memreda.evaluation.api import (
    ClassAReport,
    MetricBlock,
    Withheld,
    build_class_a_report,
    evaluate_series,
)
from memreda.forecasting.api import ForecastConfig, ModelConfig, default_registry
from tests.fixtures.synthetic.forecasting import (
    ORIGIN,
    days_from_tokens,
    noisy_weekly_tokens,
)

MODELS = ("seasonal_naive", "historical_mean", "naive")
HORIZON = 7


def results(n_series: int = 4, length: int = 140) -> list[Any]:
    out = []
    for k in range(n_series):
        tokens = noisy_weekly_tokens(length, seed=20 + k, amplitude=2)
        out.append(
            evaluate_series(
                days_from_tokens(tokens, ORIGIN),
                series_key=f"series-{k}",
                base_unit="each",
                is_discrete=True,
                origins=[ORIGIN - timedelta(days=HORIZON + 7 * j) for j in (3, 2, 1, 0)],
                horizon=HORIZON,
                models=MODELS,
                registry=default_registry(),
                forecast_cfg=ForecastConfig(),
                model_cfg=ModelConfig(),
                rng=CounterRandom(k),
            )
        )
    return out


def report(
    *, min_points: int = 1, baseline: str = "historical_mean", detail: bool = True
) -> ClassAReport:
    return build_class_a_report(
        results(),
        models=MODELS,
        baseline_id=baseline,
        horizon=HORIZON,
        spacing=7,
        rng=CounterRandom(3),
        n_resamples=100,
        min_points=min_points,
        detail=detail,
    )


def test_every_report_names_its_evidence_class_and_carries_the_optimism_notice() -> None:
    body = report().as_dict()
    assert body["evidence_class"] == "A_statistical_rolling_origin"
    assert body["optimistic"] is True
    notice = body["notice"]
    assert isinstance(notice, dict)
    assert notice["code"] == "L-E1"
    assert "optimistic" in notice["text"]
    # no accuracy or production claim appears anywhere in the machine-readable output
    text = json.dumps(body).lower()
    for claim in ("production accuracy", "expected error", "confidence score"):
        assert claim not in text


def test_the_report_is_plain_json_with_no_nan_or_infinity() -> None:
    json.dumps(report().as_dict(), allow_nan=False)
    json.dumps(report(min_points=200).as_dict(), allow_nan=False)


def test_the_baseline_is_scored_but_never_compared_with_itself() -> None:
    r = report()
    assert set(r.per_model) == set(MODELS)
    assert set(r.comparisons) == {"seasonal_naive", "naive"}
    assert r.baseline_id == "historical_mean"
    with pytest.raises(ValueError, match="one of the scored models"):
        report(baseline="ets")


def test_small_groups_are_withheld_at_the_default_minimum() -> None:
    r = report(min_points=200)
    for group in r.per_model.values():
        assert isinstance(group.headline, Withheld)
        assert group.headline.min_required == 200
        assert group.counts.total > 0  # counts are still shown
    for by_slice in r.comparisons.values():
        assert all(c.withheld for c in by_slice.values())


def test_with_a_low_minimum_metrics_and_comparisons_are_computed() -> None:
    r = report(min_points=10)
    group = r.per_model["historical_mean"]
    assert isinstance(group.headline, MetricBlock)
    assert group.headline.n_targets == group.counts.headline
    pooled = r.comparisons["seasonal_naive"]["pooled"]
    assert not pooled.withheld
    assert pooled.n_common == r.per_model["seasonal_naive"].counts.headline
    assert pooled.skill.value is not None


def test_slices_cover_pooled_stratum_class_and_horizon() -> None:
    names = set(report(min_points=1).comparisons["naive"])
    assert {"pooled", "uncensored_confirmed", "uncensored_unverified"} <= names
    assert {"horizon:1-3", "horizon:4-7", "horizon:8-14", "horizon:15-28"} <= names
    assert any(n.startswith("class:") for n in names)
    assert set(report(detail=False).comparisons["naive"]) == {"pooled"}


def test_availability_reports_where_each_model_was_scored_and_why_not() -> None:
    r = report()
    for model, row in r.availability.items():
        assert row.model_id == model
        assert row.folds_evaluated == 16  # 4 series x 4 origins, all passing the data gates
        assert row.folds_scored == 16
        assert row.reasons == {}
    assert r.folds_gate_rejected == {}
    body = r.as_dict()
    assert body["folds_requested"] == 16


def test_gate_rejected_origins_are_counted_in_the_report() -> None:
    tokens = noisy_weekly_tokens(80, seed=1)
    early_origin = ORIGIN - timedelta(days=70)  # 10 days of history: cold start
    late_origin = ORIGIN - timedelta(days=HORIZON)
    result = evaluate_series(
        days_from_tokens(tokens, ORIGIN),
        series_key="s",
        base_unit="each",
        is_discrete=True,
        origins=[early_origin, late_origin],
        horizon=HORIZON,
        models=MODELS,
        registry=default_registry(),
        forecast_cfg=ForecastConfig(),
        model_cfg=ModelConfig(),
        rng=CounterRandom(1),
    )
    r = build_class_a_report(
        [result],
        models=MODELS,
        baseline_id="historical_mean",
        horizon=HORIZON,
        spacing=7,
        rng=CounterRandom(1),
        n_resamples=20,
        min_points=1,
    )
    assert r.folds_gate_rejected == {"cold_start": 1}
    assert r.availability["naive"].reasons == {"gate:cold_start": 1}
    assert r.availability["naive"].folds_evaluated == 1


def test_the_report_is_reproducible_from_its_seed() -> None:
    assert report(min_points=10).as_dict() == report(min_points=10).as_dict()


def test_intervals_can_be_limited_to_some_slices_without_changing_any_point_estimate() -> None:
    full = report(min_points=10)
    limited = build_class_a_report(
        results(),
        models=MODELS,
        baseline_id="historical_mean",
        horizon=HORIZON,
        spacing=7,
        rng=CounterRandom(3),
        n_resamples=100,
        min_points=10,
        interval_slices=frozenset({"pooled"}),
    )
    for model, by_slice in limited.comparisons.items():
        for name, comparison in by_slice.items():
            reference = full.comparisons[model][name]
            assert comparison.skill == reference.skill  # the exact point estimate is unchanged
            assert comparison.geometric_ratio == reference.geometric_ratio
            assert comparison.n_common == reference.n_common
            if comparison.withheld:
                continue
            if name == "pooled":
                assert comparison.skill_interval == reference.skill_interval
                assert "interval_not_computed" not in comparison.flags
            else:
                assert comparison.skill_interval is None
                assert comparison.ratio_interval is None
                assert comparison.n_resamples == 0
                assert "interval_not_computed" in comparison.flags
    assert all(
        "interval_not_computed" not in c.flags
        for by_slice in full.comparisons.values()
        for c in by_slice.values()
    )


def test_each_model_is_reported_by_series_class_and_horizon_bucket() -> None:
    r = report(min_points=1)
    for model in MODELS:
        slices = r.metrics_by_slice[model]
        assert {"horizon:1-3", "horizon:4-7", "horizon:8-14", "horizon:15-28"} <= set(slices)
        assert any(name.startswith("class:") for name in slices)
        # the horizon buckets partition the model's headline targets
        headline = r.per_model[model].counts.headline
        total = 0
        for name in ("horizon:1-3", "horizon:4-7", "horizon:8-14", "horizon:15-28"):
            block = slices[name]
            total += block.n_targets
        assert total == headline
    assert "metrics_by_slice" in r.as_dict()
    assert report(detail=False).metrics_by_slice == {}


def test_sparse_classes_report_wape_pooled_only() -> None:
    """R16.3: WAPE of a rarely selling class is dominated by a few days; it stays in the pooled
    number but is not shown per class."""
    rare: list[Any] = [0, 0, 0, 5, 0, 0, 0, 0, 7, 0] * 14
    result = evaluate_series(
        days_from_tokens(rare, ORIGIN),
        series_key="rare",
        base_unit="each",
        is_discrete=True,
        origins=[ORIGIN - timedelta(days=HORIZON + 7 * j) for j in (2, 1, 0)],
        horizon=HORIZON,
        models=("historical_mean", "naive"),
        registry=default_registry(),
        forecast_cfg=ForecastConfig(),
        model_cfg=ModelConfig(),
        rng=CounterRandom(1),
    )
    r = build_class_a_report(
        [result],
        models=("historical_mean", "naive"),
        baseline_id="historical_mean",
        horizon=HORIZON,
        spacing=7,
        rng=CounterRandom(1),
        n_resamples=20,
        min_points=1,
    )
    slices = r.metrics_by_slice["historical_mean"]
    sparse = [name for name in slices if name in {"class:intermittent", "class:lumpy"}]
    assert sparse, slices.keys()
    for name in sparse:
        block = slices[name]
        assert isinstance(block, MetricBlock)
        assert block.wape.value is None
        assert block.wape.null_reason == "sparse_class_reported_pooled_only"
        assert block.mean_pinball.value is not None  # pinball, coverage and bias stay
    pooled = r.per_model["historical_mean"].headline
    assert isinstance(pooled, MetricBlock)
    assert pooled.wape.value is not None  # the pooled WAPE keeps the sparse series
