"""The class A report for a set of series (design 6.1 to 6.4, R16; I-E9, I-E11).

Per model: strata counts and metrics. Per model against the baseline: a comparison on the
targets both produced, pooled and split by stratum, series class and horizon bucket. Every
model's unavailability is counted by reason. Nothing here claims production accuracy: the
header names the evidence class and carries the optimism notice, and a group too small for a
reliable number is withheld rather than shown.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from memreda.core.random import RandomSource
from memreda.evaluation.domain.bootstrap import DEFAULT_RESAMPLES
from memreda.evaluation.domain.compare import Comparison, compare_models
from memreda.evaluation.domain.evidence import EvidenceHeader, class_a_header
from memreda.evaluation.domain.metrics import (
    HORIZON_BUCKETS,
    MIN_SCORED_POINTS,
    GroupReport,
    Metric,
    MetricBlock,
    ScoredTarget,
    Withheld,
    group_report,
    horizon_bucket,
    metric_block,
)
from memreda.evaluation.domain.rolling import RollingResult
from memreda.evaluation.domain.strata import HEADLINE, Stratum

SPARSE_CLASSES = frozenset({"intermittent", "lumpy"})
# R16.3: for sparse series WAPE is reported pooled only (a per-class WAPE of rare sales is
# dominated by a few days). The pooled number keeps them.
REASON_SPARSE_POOLED_ONLY = "sparse_class_reported_pooled_only"


@dataclass(frozen=True, slots=True)
class ModelAvailability:
    """Where a model produced something, and why it did not elsewhere (I-E9)."""

    model_id: str
    folds_evaluated: int  # (series, origin) pairs where a model could be tried
    folds_scored: int  # of those, where this model produced a forecast
    reasons: dict[str, int]

    def as_dict(self) -> dict[str, object]:
        return {
            "model_id": self.model_id,
            "folds_evaluated": self.folds_evaluated,
            "folds_scored": self.folds_scored,
            "unavailable_reasons": dict(sorted(self.reasons.items())),
        }


@dataclass(frozen=True, slots=True)
class BacktestReport:
    header: EvidenceHeader
    horizon: int
    spacing: int
    models: tuple[str, ...]
    baseline_id: str
    n_series: int
    min_points: int
    n_resamples: int
    folds_requested: int
    folds_gate_rejected: dict[str, int]
    availability: dict[str, ModelAvailability]
    per_model: dict[str, GroupReport]
    comparisons: dict[str, dict[str, Comparison]]
    metrics_by_slice: dict[str, dict[str, MetricBlock | Withheld]] = field(default_factory=dict)
    # Class B: origins left out before scoring, by reason, and what was known at each origin.
    excluded_origins: dict[str, int] = field(default_factory=dict)
    origin_knowledge: tuple[dict[str, object], ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            **self.header.as_dict(),
            "horizon": self.horizon,
            "origin_spacing_days": self.spacing,
            "models": list(self.models),
            "baseline_id": self.baseline_id,
            "n_series": self.n_series,
            "min_scored_points": self.min_points,
            "bootstrap_resamples": self.n_resamples,
            "folds_requested": self.folds_requested,
            "folds_rejected_by_data_gate": dict(sorted(self.folds_gate_rejected.items())),
            "origins_excluded": dict(sorted(self.excluded_origins.items())),
            "origin_knowledge": list(self.origin_knowledge),
            "availability": {k: v.as_dict() for k, v in self.availability.items()},
            "metrics": {k: v.as_dict() for k, v in self.per_model.items()},
            "metrics_by_slice": {
                model: {name: block.as_dict() for name, block in by_slice.items()}
                for model, by_slice in self.metrics_by_slice.items()
            },
            "comparisons": {
                model: {name: c.as_dict() for name, c in by_slice.items()}
                for model, by_slice in self.comparisons.items()
            },
        }


SliceFilter = Callable[[ScoredTarget], bool]


def model_metric_slices(
    targets: Sequence[ScoredTarget], *, min_points: int
) -> dict[str, MetricBlock | Withheld]:
    """Headline metrics of one model by series class and by horizon bucket (R16.2)."""
    headline = [t for t in targets if t.stratum in HEADLINE]
    out: dict[str, MetricBlock | Withheld] = {}
    for series_class in sorted({t.series_class for t in headline}):
        block = metric_block(
            [t for t in headline if t.series_class == series_class], min_points=min_points
        )
        if series_class in SPARSE_CLASSES and isinstance(block, MetricBlock):
            block = replace(block, wape=Metric(None, REASON_SPARSE_POOLED_ONLY, block.n_targets))
        out[f"class:{series_class}"] = block
    for label, low, high in HORIZON_BUCKETS:
        out[f"horizon:{label}"] = metric_block(
            [t for t in headline if low <= t.horizon_step <= high], min_points=min_points
        )
    return out


def comparison_slices(classes: Sequence[str]) -> dict[str, SliceFilter]:
    """Pooled, then by stratum, series class and horizon bucket (R16.2)."""
    slices: dict[str, SliceFilter] = {
        "pooled": lambda t: True,
        "uncensored_confirmed": lambda t: t.stratum is Stratum.UNCENSORED_CONFIRMED,
        "uncensored_unverified": lambda t: t.stratum is Stratum.UNCENSORED_UNVERIFIED,
    }
    for series_class in sorted(set(classes)):
        slices[f"class:{series_class}"] = lambda t, c=series_class: t.series_class == c  # type: ignore[misc]
    for label in ("1-3", "4-7", "8-14", "15-28"):
        slices[f"horizon:{label}"] = lambda t, b=label: horizon_bucket(t.horizon_step) == b  # type: ignore[misc]
    return slices


def build_class_a_report(
    results: Sequence[RollingResult],
    *,
    models: Sequence[str],
    baseline_id: str,
    horizon: int,
    spacing: int,
    rng: RandomSource,
    n_resamples: int = DEFAULT_RESAMPLES,
    min_points: int = MIN_SCORED_POINTS,
    detail: bool = True,
    interval_slices: frozenset[str] | None = None,
    header: EvidenceHeader | None = None,
    excluded_origins: dict[str, int] | None = None,
    origin_knowledge: tuple[dict[str, object], ...] = (),
) -> BacktestReport:
    """``interval_slices`` limits which comparison slices get a bootstrap interval.

    ``None`` (the default) bootstraps every slice. The others keep their exact point
    estimate and carry the flag ``interval_not_computed``.
    """
    if baseline_id not in models:
        raise ValueError("the baseline must be one of the scored models")
    all_targets = [t for r in results for t in r.targets]
    by_model: dict[str, list[ScoredTarget]] = {m: [] for m in models}
    for target in all_targets:
        by_model[target.model_id].append(target)

    rejected: Counter[str] = Counter()
    evaluated = 0
    for result in results:
        for fold in result.folds:
            if fold.evaluated:
                evaluated += 1
            elif fold.gate_reason is not None:
                rejected[fold.gate_reason] += 1

    availability: dict[str, ModelAvailability] = {}
    for model_id in models:
        reasons: Counter[str] = Counter()
        for result in results:
            reasons.update({k: v for k, v in result.unavailable.get(model_id, {}).items()})
        scored_folds = {(t.series_key, t.origin) for t in by_model[model_id]}
        availability[model_id] = ModelAvailability(
            model_id, evaluated, len(scored_folds), dict(reasons)
        )

    per_model = {m: group_report(by_model[m], min_points=min_points) for m in models}

    slices = (
        comparison_slices([t.series_class for t in all_targets])
        if detail
        else {"pooled": lambda t: True}
    )
    comparisons: dict[str, dict[str, Comparison]] = {}
    for model_id in models:
        if model_id == baseline_id:
            continue
        by_slice: dict[str, Comparison] = {}
        for name, keep in slices.items():
            by_slice[name] = compare_models(
                [t for t in by_model[model_id] if keep(t)],
                [t for t in by_model[baseline_id] if keep(t)],
                model_id=model_id,
                baseline_id=baseline_id,
                horizon=horizon,
                spacing=spacing,
                rng=rng.spawn("compare", model_id, name),
                n_resamples=n_resamples
                if interval_slices is None or name in interval_slices
                else 0,
                min_points=min_points,
            )
        comparisons[model_id] = by_slice

    metrics_by_slice = (
        {m: model_metric_slices(by_model[m], min_points=min_points) for m in models}
        if detail
        else {}
    )
    return BacktestReport(
        header=header or class_a_header(),
        horizon=horizon,
        spacing=spacing,
        models=tuple(models),
        baseline_id=baseline_id,
        n_series=len(results),
        min_points=min_points,
        n_resamples=n_resamples,
        folds_requested=sum(len(r.folds) for r in results),
        folds_gate_rejected=dict(rejected),
        availability=availability,
        per_model=per_model,
        comparisons=comparisons,
        metrics_by_slice=metrics_by_slice,
        excluded_origins=dict(excluded_origins or {}),
        origin_knowledge=origin_knowledge,
    )


# The report was class A only when it was named; the name is kept for existing callers.
ClassAReport = BacktestReport
build_report = build_class_a_report
