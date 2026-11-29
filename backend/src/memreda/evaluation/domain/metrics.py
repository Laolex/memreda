"""Forecast metrics (design 6.2, R15; I-E2, I-E3, I-E6, I-E7).

Per-target losses and every aggregate that is a ratio of sums are exact rationals, so a model
compared with itself scores exactly zero and no tolerance hides a defect. Only the Wilson
interval, which needs a square root, uses floats.

A metric whose denominator is zero is ``None`` with a reason code. It is never 0, infinity or
NaN (I-E6). Cross-series aggregates are ratios of sums, not means of ratios (I-E7). A group
with too few scored targets reports counts only (R15.7).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from fractions import Fraction

from memreda.evaluation.domain.strata import HEADLINE, Stratum, StratumCounts, count_strata
from memreda.forecasting.api import (
    CENTRAL_INTERVALS,
    LEVEL_LABELS,
    LEVELS,
    MEDIAN_INDEX,
    fraction_to_decimal6,
)

MIN_SCORED_POINTS = 200
MASE_LAG_DAYS = 7
MASE_MIN_PAIRS = 14
MASE_CLASSES = frozenset({"smooth", "erratic"})
WILSON_Z = 1.959963984540054  # 97.5th percentile of the standard normal

REASON_ZERO_ACTUALS = "zero_actuals"
REASON_NO_TARGETS = "no_targets"
REASON_NO_DEFINED_SCALE = "no_defined_scale"
REASON_CLASS_NOT_APPLICABLE = "class_not_applicable"
REASON_TOO_FEW_PAIRS = "too_few_pairs"
REASON_ZERO_SCALE = "zero_scale"
REASON_TOO_FEW_TARGETS = "too_few_targets"

HORIZON_BUCKETS: tuple[tuple[str, int, int], ...] = (
    ("1-3", 1, 3),
    ("4-7", 4, 7),
    ("8-14", 8, 14),
    ("15-28", 15, 28),
)


def horizon_bucket(step: int) -> str:
    for label, low, high in HORIZON_BUCKETS:
        if low <= step <= high:
            return label
    raise ValueError(f"horizon step {step} is outside 1..28")


_MICRO = 10**6  # quantities have at most six decimal places
_LEVEL_PERCENT = tuple(p.numerator * (100 // p.denominator) for p in LEVELS)


def _micro(value: Fraction) -> int | None:
    """``value`` in millionths when that is a whole number, else ``None`` (exact, no rounding)."""
    if _MICRO % value.denominator:
        return None
    return value.numerator * (_MICRO // value.denominator)


def _level_losses(actual: Fraction, quantiles: tuple[Fraction, ...]) -> tuple[Fraction, ...]:
    """Pinball loss at each grid level, exactly.

    In millionths the loss at level ``k/100`` is ``max(k * gap, (k - 100) * gap) / (100 * 10**6)``
    with ``gap = y - q`` an integer, so the whole computation is integer arithmetic and one
    ``Fraction`` per level. Values with more than six decimals (not expected) use the slower
    exact ``pinball`` instead.
    """
    y = _micro(actual)
    scaled = [_micro(q) for q in quantiles]
    if y is None or any(q is None for q in scaled):
        return tuple(pinball(p, actual, q) for p, q in zip(LEVELS, quantiles, strict=True))
    denominator = 100 * _MICRO
    losses = []
    for percent, q in zip(_LEVEL_PERCENT, scaled, strict=True):
        gap = y - q  # type: ignore[operator]
        losses.append(Fraction(max(percent * gap, (percent - 100) * gap), denominator))
    return tuple(losses)


@dataclass(frozen=True, slots=True)
class ScoredTarget:
    """One forecast of one target day, with its actual and the facts needed to score it."""

    model_id: str
    series_key: str
    origin: date
    target_date: date
    horizon_step: int
    stratum: Stratum
    series_class: str
    actual: Fraction | None  # None only for the missing stratum
    quantiles: tuple[Fraction, ...]  # the nine grid levels
    mean: Fraction
    mase_scale: Fraction | None = None
    mase_scale_reason: str | None = None
    # Derived once at construction: each target is scored at every level in every slice, and a
    # profile of a 20-product preview showed recomputing it dominated the run time.
    _levels: tuple[Fraction, ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _mean_pinball: Fraction | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if len(self.quantiles) != len(LEVELS):
            raise ValueError("a scored target needs the full quantile grid")
        if (self.stratum is Stratum.MISSING) != (self.actual is None):
            raise ValueError("exactly the missing stratum has no actual")
        if self.actual is not None:
            levels = _level_losses(self.actual, self.quantiles)
            object.__setattr__(self, "_levels", levels)
            object.__setattr__(self, "_mean_pinball", sum(levels, Fraction(0)) / len(levels))

    @property
    def key(self) -> tuple[str, date, date]:
        return (self.series_key, self.origin, self.target_date)

    @property
    def median(self) -> Fraction:
        return self.quantiles[MEDIAN_INDEX]


# ---------------------------------------------------------------- per-target losses
def _actual(target: ScoredTarget) -> Fraction:
    if target.actual is None:
        raise ValueError("a missing actual is never scored (I-E3)")
    return target.actual


def absolute_error(target: ScoredTarget) -> Fraction:
    return abs(_actual(target) - target.median)


def signed_error(target: ScoredTarget) -> Fraction:
    """Mean minus actual: positive means the forecast was too high."""
    return target.mean - _actual(target)


def pinball(level: Fraction, actual: Fraction, quantile: Fraction) -> Fraction:
    """``max(p (y - q), (p - 1)(y - q))``: nonnegative, zero only when ``y = q`` (I-E2)."""
    gap = actual - quantile
    return max(level * gap, (level - 1) * gap)


def pinball_by_level(target: ScoredTarget) -> tuple[Fraction, ...]:
    _actual(target)  # a missing actual is never scored (I-E3)
    levels = target._levels
    if levels is None:
        raise ValueError("a target with an actual always has its losses")
    return levels


def mean_pinball(target: ScoredTarget) -> Fraction:
    """Average over the nine levels: the per-target loss used in comparisons."""
    _actual(target)
    loss = target._mean_pinball
    if loss is None:
        raise ValueError("a target with an actual always has its loss")
    return loss


def interval_hit(target: ScoredTarget, lower: int, upper: int) -> bool:
    y = _actual(target)
    return target.quantiles[lower] <= y <= target.quantiles[upper]


# ---------------------------------------------------------------- reporting types
@dataclass(frozen=True, slots=True)
class Metric:
    """A value, or ``None`` with the reason it is undefined. ``n`` counts contributing targets."""

    value: Fraction | float | None
    null_reason: str | None = None
    n: int = 0

    def __post_init__(self) -> None:
        if (self.value is None) == (self.null_reason is None):
            raise ValueError("a metric has a value or a null reason, never both and never neither")

    def as_dict(self) -> dict[str, object]:
        if self.value is None:
            shown: str | None = None
        elif isinstance(self.value, Fraction):
            shown = str(fraction_to_decimal6(self.value))
        else:
            shown = f"{self.value:.6f}"
        return {"value": shown, "null_reason": self.null_reason, "n": self.n}


def ratio_metric(numerator: Fraction, denominator: Fraction, n: int) -> Metric:
    """A ratio of sums, undefined (never zero) when the denominator is zero (I-E6)."""
    if denominator == 0:
        return Metric(None, REASON_ZERO_ACTUALS, n)
    return Metric(numerator / denominator, None, n)


def wilson_interval(hits: int, n: int, z: float = WILSON_Z) -> tuple[float, float] | None:
    """Wilson score interval for a binomial proportion. ``None`` when ``n`` is zero."""
    if n <= 0:
        return None
    p = hits / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass(frozen=True, slots=True)
class ReliabilityRow:
    """How often the actual fell at or below a quantile, against the nominal level."""

    level: str
    nominal: Fraction
    hits: int
    n: int
    rate: Fraction
    wilson_low: float
    wilson_high: float

    def as_dict(self) -> dict[str, object]:
        return {
            "level": self.level,
            "nominal": self.level,
            "hits": self.hits,
            "n": self.n,
            "rate": str(fraction_to_decimal6(self.rate)),
            "wilson_low": round(self.wilson_low, 6),
            "wilson_high": round(self.wilson_high, 6),
        }


VERDICT_CONSISTENT = "consistent"
VERDICT_UNDER = "under_covering"
VERDICT_OVER = "over_covering"


@dataclass(frozen=True, slots=True)
class CalibrationRow:
    """Central-interval coverage against its nominal level, with a Wilson 95% interval.

    ``under_covering`` when even the upper Wilson bound is below nominal: the intervals are too
    narrow, a defect. ``over_covering`` when the lower bound is above nominal: wider than
    claimed. For a whole-unit product over-coverage is expected (a discrete quantile includes
    the whole step), so it is reported, not flagged as a defect (R15.8).
    """

    nominal: str
    hits: int
    n: int
    wilson_low: float
    wilson_high: float
    verdict: str

    def as_dict(self) -> dict[str, object]:
        return {
            "nominal": self.nominal,
            "hits": self.hits,
            "n": self.n,
            "wilson_low": round(self.wilson_low, 6),
            "wilson_high": round(self.wilson_high, 6),
            "verdict": self.verdict,
        }


def calibration_row(nominal: str, hits: int, n: int) -> CalibrationRow:
    interval = wilson_interval(hits, n)
    low, high = interval if interval is not None else (0.0, 1.0)
    level = int(nominal) / 100
    verdict = VERDICT_UNDER if high < level else VERDICT_OVER if low > level else VERDICT_CONSISTENT
    return CalibrationRow(nominal, hits, n, low, high, verdict)


@dataclass(frozen=True, slots=True)
class MetricBlock:
    n_targets: int
    mae: Metric
    wape: Metric
    bias: Metric
    relative_bias: Metric
    mase: Metric
    mean_pinball: Metric
    wql: dict[str, Metric]
    coverage: dict[str, Metric]
    reliability: tuple[ReliabilityRow, ...]
    calibration: tuple[CalibrationRow, ...] = ()
    withheld: bool = field(default=False)

    @property
    def flags(self) -> tuple[str, ...]:
        """``under_covering:<nominal>`` for every interval that is demonstrably too narrow."""
        return tuple(
            f"{VERDICT_UNDER}:{c.nominal}" for c in self.calibration if c.verdict == VERDICT_UNDER
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "withheld": False,
            "n_targets": self.n_targets,
            "mae": self.mae.as_dict(),
            "wape": self.wape.as_dict(),
            "bias": self.bias.as_dict(),
            "relative_bias": self.relative_bias.as_dict(),
            "mase": self.mase.as_dict(),
            "mean_pinball": self.mean_pinball.as_dict(),
            "wql": {k: v.as_dict() for k, v in self.wql.items()},
            "coverage": {k: v.as_dict() for k, v in self.coverage.items()},
            "reliability": [row.as_dict() for row in self.reliability],
            "calibration": [row.as_dict() for row in self.calibration],
            "flags": list(self.flags),
        }


@dataclass(frozen=True, slots=True)
class Withheld:
    """Too few targets for a reliable number: counts only (R15.7)."""

    n_targets: int
    min_required: int
    reason: str = REASON_TOO_FEW_TARGETS
    withheld: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "withheld": True,
            "n_targets": self.n_targets,
            "min_required": self.min_required,
            "reason": self.reason,
        }


def metric_block(
    targets: Sequence[ScoredTarget], *, min_points: int = MIN_SCORED_POINTS
) -> MetricBlock | Withheld:
    """Aggregate scored targets (all with an actual). Pooled ratios of sums, no means of ratios."""
    if len(targets) < min_points:
        return Withheld(len(targets), min_points)
    n = len(targets)
    if n == 0:  # min_points of 0 was asked for; still never divide by zero
        return Withheld(0, min_points, REASON_NO_TARGETS)
    zero = Fraction(0)
    actuals = [_actual(t) for t in targets]
    total_actual = sum(actuals, zero)
    abs_errors = [absolute_error(t) for t in targets]
    signed = [signed_error(t) for t in targets]
    losses = [pinball_by_level(t) for t in targets]
    sum_abs = sum(abs_errors, zero)
    sum_signed = sum(signed, zero)

    wql: dict[str, Metric] = {}
    for i, label in enumerate(LEVEL_LABELS):
        level_sum = sum((row[i] for row in losses), zero)
        value = ratio_metric(2 * level_sum, total_actual, n)
        wql[label] = value

    coverage: dict[str, Metric] = {}
    calibration: list[CalibrationRow] = []
    for nominal, (low, high) in CENTRAL_INTERVALS.items():
        hits = sum(1 for t in targets if interval_hit(t, low, high))
        coverage[nominal] = Metric(Fraction(hits, n), None, n)
        calibration.append(calibration_row(nominal, hits, n))

    reliability: list[ReliabilityRow] = []
    for i, (label, level) in enumerate(zip(LEVEL_LABELS, LEVELS, strict=True)):
        hits = sum(1 for t, y in zip(targets, actuals, strict=True) if y <= t.quantiles[i])
        interval = wilson_interval(hits, n)
        low_w, high_w = interval if interval is not None else (0.0, 1.0)
        reliability.append(ReliabilityRow(label, level, hits, n, Fraction(hits, n), low_w, high_w))

    per_target_pinball = [sum(row, zero) / len(LEVELS) for row in losses]
    return MetricBlock(
        n_targets=n,
        mae=Metric(sum_abs / n, None, n),
        wape=ratio_metric(sum_abs, total_actual, n),
        bias=Metric(sum_signed / n, None, n),
        relative_bias=ratio_metric(sum_signed, total_actual, n),
        mase=_mase(targets),
        mean_pinball=Metric(sum(per_target_pinball, zero) / n, None, n),
        wql=wql,
        coverage=coverage,
        reliability=tuple(reliability),
        calibration=tuple(calibration),
    )


def _mase(targets: Sequence[ScoredTarget]) -> Metric:
    """Mean scaled error over targets with a defined scale (smooth and erratic series only)."""
    scaled = [
        absolute_error(t) / t.mase_scale
        for t in targets
        if t.mase_scale is not None and t.series_class in MASE_CLASSES
    ]
    if not scaled:
        reasons = {t.mase_scale_reason for t in targets if t.mase_scale_reason}
        reason = next(iter(sorted(reasons))) if len(reasons) == 1 else REASON_NO_DEFINED_SCALE
        return Metric(None, reason, 0)
    return Metric(sum(scaled, Fraction(0)) / len(scaled), None, len(scaled))


def mase_scale(
    lag_pairs: Sequence[tuple[date, Decimal, Decimal]], series_class: str
) -> tuple[Fraction | None, str | None]:
    """In-sample scale: mean ``|y(d + 7) - y(d)|`` over usable calendar pairs of the window.

    Defined only for smooth and erratic series with at least 14 pairs and a nonzero scale.
    """
    if series_class not in MASE_CLASSES:
        return None, REASON_CLASS_NOT_APPLICABLE
    if len(lag_pairs) < MASE_MIN_PAIRS:
        return None, REASON_TOO_FEW_PAIRS
    total = sum((abs(Fraction(b) - Fraction(a)) for _, a, b in lag_pairs), Fraction(0))
    scale = total / len(lag_pairs)
    if scale == 0:
        return None, REASON_ZERO_SCALE
    return scale, None


# ---------------------------------------------------------------- groups
@dataclass(frozen=True, slots=True)
class GroupReport:
    """Everything reported for one group of targets (one model, optionally one slice)."""

    counts: StratumCounts
    headline: MetricBlock | Withheld
    confirmed: MetricBlock | Withheld
    unverified: MetricBlock | Withheld
    censored: MetricBlock | Withheld  # a lower bound on demand: never mixed into the headline

    def as_dict(self) -> dict[str, object]:
        return {
            "counts": self.counts.as_dict(),
            "headline": self.headline.as_dict(),
            "uncensored_confirmed": self.confirmed.as_dict(),
            "uncensored_unverified": self.unverified.as_dict(),
            "censored": self.censored.as_dict(),
        }


def group_report(
    targets: Sequence[ScoredTarget], *, min_points: int = MIN_SCORED_POINTS
) -> GroupReport:
    """Partition targets into strata (I-E10), score each stratum set, count what was excluded."""
    counts = count_strata(t.stratum for t in targets)
    if counts.total != len(targets):  # a partition by construction (I-E10); never silently wrong
        raise ValueError("strata do not partition the targets")

    def pick(*strata: Stratum) -> list[ScoredTarget]:
        return [t for t in targets if t.stratum in strata]

    return GroupReport(
        counts=counts,
        headline=metric_block([t for t in targets if t.stratum in HEADLINE], min_points=min_points),
        confirmed=metric_block(pick(Stratum.UNCENSORED_CONFIRMED), min_points=min_points),
        unverified=metric_block(pick(Stratum.UNCENSORED_UNVERIFIED), min_points=min_points),
        censored=metric_block(pick(Stratum.CENSORED), min_points=min_points),
    )
