"""Model interface and result types (design 4.2; I-F2, I-F3, I-F9, I-F13).

A model is pure: it receives a calendar-aware series view, its profile, a config and a
random stream, and returns a ``ForecastResult`` or a typed ``ModelFailure``. It never raises
for valid input and never reads a clock. ``validate_result`` is the single shared check that
every model result must pass before it is accepted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any, ClassVar, Protocol

from memreda.core.random import RandomSource
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.families import AnyDistribution
from memreda.forecasting.domain.quantiles import (
    LEVELS,
    MEDIAN_INDEX,
    InvalidDistribution,
    check_quantiles,
)
from memreda.forecasting.domain.series import SeriesProfile, SeriesView
from memreda.forecasting.domain.windows import WindowDistribution


@dataclass(frozen=True, slots=True)
class Eligibility:
    eligible: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelFailure:
    """A typed runtime failure (post-fit validity, numerics). Stored, never swallowed."""

    code: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class DayForecast:
    target_date: date
    horizon_step: int
    distribution: AnyDistribution
    derivation: dict[str, Any] = field(default_factory=dict)

    def quantiles(self) -> tuple[Decimal, ...]:
        return self.distribution.quantiles()

    @property
    def median(self) -> Decimal:
        return self.quantiles()[MEDIAN_INDEX]

    @property
    def mean(self) -> Decimal:
        return self.distribution.mean()

    def spec(self) -> dict[str, Any]:
        return {**self.distribution.spec(), "derivation": self.derivation}


@dataclass(frozen=True, slots=True)
class ForecastResult:
    days: tuple[DayForecast, ...]
    params: dict[str, Any]
    flags: frozenset[str]
    # Cumulative windows need a joint distribution; the baselines define none (R10.4).
    windows: tuple[WindowDistribution, ...] | None = None


class ForecastModel(Protocol):
    model_id: ClassVar[str]
    version: ClassVar[str]

    def eligibility(
        self, view: SeriesView, profile: SeriesProfile, horizon: int, cfg: ModelConfig
    ) -> Eligibility: ...

    def forecast(
        self,
        view: SeriesView,
        profile: SeriesProfile,
        horizon: int,
        cfg: ModelConfig,
        rng: RandomSource,
    ) -> ForecastResult | ModelFailure: ...


def validate_result(
    result: ForecastResult, *, origin: date, horizon: int, is_discrete: bool
) -> None:
    """Raise ``InvalidDistribution`` unless the result honours the contract (I-F2, I-F3, I-F9)."""
    if len(result.days) != horizon:
        raise InvalidDistribution("wrong_horizon_length", f"{len(result.days)} != {horizon}")
    for step, day in enumerate(result.days, start=1):
        if day.horizon_step != step or day.target_date != origin + timedelta(days=step):
            raise InvalidDistribution("misaligned_target", f"step {step}")
        quantiles = day.quantiles()
        check_quantiles(quantiles, is_discrete=is_discrete)
        if day.distribution.quantile(LEVELS[MEDIAN_INDEX]) != quantiles[MEDIAN_INDEX]:
            raise InvalidDistribution("median_inconsistent")
        mean = day.mean
        if not mean.is_finite() or mean < 0:
            raise InvalidDistribution("invalid_mean", str(mean))
        if isinstance(day.distribution, Empirical):
            support = day.distribution.values
            if not support[0] <= day.distribution.mean_exact() <= support[-1]:
                raise InvalidDistribution("mean_outside_support")
    if result.windows is not None:
        validate_windows(result, horizon=horizon, is_discrete=is_discrete)


def validate_windows(result: ForecastResult, *, horizon: int, is_discrete: bool) -> None:
    """I-F10 (mean is the sum of daily means), I-F17 (dependence stated), I-F19 (nondecreasing
    in ``k``), plus the per-window quantile contract."""
    windows = result.windows or ()
    if [w.days for w in windows] != list(range(1, horizon + 1)):
        raise InvalidDistribution("window_lengths", "one window per length 1..H")
    total = Fraction(0)
    previous: tuple[Decimal, ...] | None = None
    for window, day in zip(windows, result.days, strict=True):
        check_quantiles(window.quantiles, is_discrete=is_discrete)
        total += day.distribution.mean_exact()
        if window.mean != total:
            raise InvalidDistribution("window_mean", f"k={window.days}: not the sum of days")
        if not window.dependence or window.mc_paths < 1:
            raise InvalidDistribution("window_method", "dependence and path count are required")
        if previous is not None and any(
            a > b for a, b in zip(previous, window.quantiles, strict=True)
        ):
            raise InvalidDistribution("window_not_monotone", f"k={window.days}")
        previous = window.quantiles
