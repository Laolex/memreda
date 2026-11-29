"""Comparing a model with a baseline on identical targets (design 6.4; I-E7, I-E9).

* **Skill** ``1 - sum(L_model) / sum(L_baseline)`` pooled over the targets both models were
  scored on. Pooled, so high-volume series dominate. Undefined (not zero) when the baseline's
  total loss is zero.
* **Geometric loss ratio** ``exp(mean_s log(L_model,s / L_baseline,s))`` over series, so a few
  large series do not dominate.
* Intervals come from a seeded block bootstrap (``bootstrap.py``), labelled as sampling
  variation of a backtest only.

``L`` is the mean pinball loss over the nine grid levels. A model is compared only on targets
both models produced, and the size of that intersection is reported (I-E9). A comparison on
fewer than ``min_points`` targets is withheld, not computed.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from memreda.core.random import RandomSource
from memreda.evaluation.domain.bootstrap import (
    DEFAULT_RESAMPLES,
    BootstrapResult,
    SeriesLossPath,
    bootstrap_comparison,
)
from memreda.evaluation.domain.metrics import (
    MIN_SCORED_POINTS,
    REASON_TOO_FEW_TARGETS,
    Metric,
    ScoredTarget,
    mean_pinball,
)
from memreda.evaluation.domain.strata import HEADLINE

REASON_ZERO_BASELINE_LOSS = "zero_baseline_loss"
REASON_NO_POSITIVE_SERIES = "no_series_with_positive_losses"
REASON_NO_COMMON_TARGETS = "no_common_targets"
FEW_SERIES_THRESHOLD = 10
FLAG_FEW_SERIES = "interval_unreliable_few_series"
FLAG_UNDEFINED_RESAMPLES = "some_resamples_undefined"
# The interval was deliberately not computed (a preview computes it for the pooled
# comparison only). The point skill is exact; only its sampling interval is absent.
FLAG_INTERVAL_NOT_COMPUTED = "interval_not_computed"


@dataclass(frozen=True, slots=True)
class Comparison:
    model_id: str
    baseline_id: str
    n_common: int  # targets both models were scored on (headline strata)
    n_model_scored: int  # headline targets of the model
    n_series: int
    withheld: bool
    skill: Metric
    geometric_ratio: Metric
    skill_interval: tuple[float, float] | None
    ratio_interval: tuple[float, float] | None
    n_resamples: int
    flags: tuple[str, ...]

    @property
    def intersection_share(self) -> Fraction | None:
        """Share of the model's scored targets that the baseline also covers."""
        return Fraction(self.n_common, self.n_model_scored) if self.n_model_scored else None

    def as_dict(self) -> dict[str, object]:
        share = self.intersection_share
        return {
            "model_id": self.model_id,
            "baseline_id": self.baseline_id,
            "withheld": self.withheld,
            "n_common_targets": self.n_common,
            "n_model_targets": self.n_model_scored,
            "intersection_share": None if share is None else round(float(share), 6),
            "n_series": self.n_series,
            "skill": self.skill.as_dict(),
            "geometric_loss_ratio": self.geometric_ratio.as_dict(),
            "skill_interval": _interval(self.skill_interval),
            "geometric_ratio_interval": _interval(self.ratio_interval),
            "n_resamples": self.n_resamples,
            "flags": list(self.flags),
        }


def _interval(pair: tuple[float, float] | None) -> list[float] | None:
    return None if pair is None else [round(pair[0], 6), round(pair[1], 6)]


def _headline(targets: Sequence[ScoredTarget]) -> list[ScoredTarget]:
    return [t for t in targets if t.stratum in HEADLINE]


def compare_models(
    model_targets: Sequence[ScoredTarget],
    baseline_targets: Sequence[ScoredTarget],
    *,
    model_id: str,
    baseline_id: str,
    horizon: int,
    spacing: int,
    rng: RandomSource,
    n_resamples: int = DEFAULT_RESAMPLES,
    min_points: int = MIN_SCORED_POINTS,
) -> Comparison:
    model_scored = _headline(model_targets)
    baseline_index = {t.key: t for t in _headline(baseline_targets)}
    common: list[tuple[ScoredTarget, ScoredTarget]] = []
    for target in model_scored:
        other = baseline_index.get(target.key)
        if other is None:
            continue
        if other.actual != target.actual or other.stratum is not target.stratum:
            raise ValueError("the same target day must have the same actual for both models")
        common.append((target, other))

    n_series = len({m.series_key for m, _ in common})
    if len(common) < min_points or not common:
        reason = REASON_NO_COMMON_TARGETS if not common else REASON_TOO_FEW_TARGETS
        none = Metric(None, reason, len(common))
        return Comparison(
            model_id, baseline_id, len(common), len(model_scored), n_series, True,
            none, none, None, None, 0, (),
        )  # fmt: skip

    zero = Fraction(0)
    per_origin: dict[str, dict[date, list[Fraction]]] = defaultdict(
        lambda: defaultdict(lambda: [zero, zero])
    )
    total_model = total_base = zero
    for model_target, base_target in common:
        lm, lb = mean_pinball(model_target), mean_pinball(base_target)
        total_model += lm
        total_base += lb
        cell = per_origin[model_target.series_key][model_target.origin]
        cell[0] += lm
        cell[1] += lb

    n = len(common)
    skill = (
        Metric(1 - total_model / total_base, None, n)
        if total_base > 0
        else Metric(None, REASON_ZERO_BASELINE_LOSS, n)
    )

    paths: list[SeriesLossPath] = []
    logs: list[float] = []
    for series_key in sorted(per_origin):
        origins = sorted(per_origin[series_key])
        model_losses = [per_origin[series_key][o][0] for o in origins]
        base_losses = [per_origin[series_key][o][1] for o in origins]
        paths.append(
            SeriesLossPath.of([float(x) for x in model_losses], [float(x) for x in base_losses])
        )
        s_model, s_base = sum(model_losses, zero), sum(base_losses, zero)
        if s_model > 0 and s_base > 0:
            logs.append(math.log(float(s_model / s_base)))
    ratio = (
        Metric(math.exp(math.fsum(logs) / len(logs)), None, len(logs))
        if logs
        else Metric(None, REASON_NO_POSITIVE_SERIES, 0)
    )

    flags: list[str] = []
    if n_series < FEW_SERIES_THRESHOLD:
        flags.append(FLAG_FEW_SERIES)
    if n_resamples == 0:
        flags.append(FLAG_INTERVAL_NOT_COMPUTED)
        boot = BootstrapResult(None, None, 0, 0, 0, 0)
    else:
        boot = bootstrap_comparison(
            paths, horizon=horizon, spacing=spacing, rng=rng, n_resamples=n_resamples
        )
        if boot.n_undefined_skill or boot.n_undefined_ratio:
            flags.append(FLAG_UNDEFINED_RESAMPLES)
    return Comparison(
        model_id,
        baseline_id,
        n,
        len(model_scored),
        n_series,
        False,
        skill,
        ratio,
        boot.skill,
        boot.geometric_ratio,
        boot.n_resamples,
        tuple(flags),
    )
