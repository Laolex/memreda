"""Forecast configuration. Every default is an unvalidated placeholder (D-F1, R20.3).

The config is part of the config hash, so changing any default changes every hash that
depends on it. Decimals are written as exact text, never as JSON numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Any

from memreda.core.decimal import decimal_str

QUANTILE_GRID_ID = "q9-v1"
QUANTILE_LEVELS: tuple[Fraction, ...] = tuple(
    Fraction(p, 100) for p in (1, 5, 10, 25, 50, 75, 90, 95, 99)
)
MAX_WINDOW_DAYS = 366
MAX_HORIZON_DAYS = 28


class PreExposurePolicy(StrEnum):
    MASK = "mask"
    KEEP = "keep"


@dataclass(frozen=True, slots=True)
class ForecastConfig:
    """Series construction and gate parameters. Model parameters live with each model."""

    window_days: int = 182
    # Gates (design 3.4)
    min_span_days: int = 14  # G1: calendar span of known history
    min_usable_days: int = 14  # G3/G4
    min_usable_fraction: Fraction = Fraction(1, 2)  # G3/G4: usable / span
    recent_days: int = 7  # G2 and the recent_gap flag
    # Classification (Syntetos-Boylan; literature defaults, unvalidated here, D-F4)
    adi_cutoff: Decimal = Decimal("1.32")
    cv2_cutoff: Decimal = Decimal("0.49")
    # Exposure (design 3.3)
    pre_exposure_policy: PreExposurePolicy = PreExposurePolicy.MASK
    # Flags
    short_history_days: int = 28
    few_demand_events: int = 10
    stockouts_undetectable_share: Fraction = Fraction(1, 2)
    discontinued_min_days: int = 28
    discontinued_interval_multiple: int = 4
    # G0: a stored quantity above this is outside what float kernels can sum safely
    max_quantity: Decimal = Decimal("1e12")

    def __post_init__(self) -> None:
        if not 1 <= self.window_days <= MAX_WINDOW_DAYS:
            raise ValueError(f"window_days must be in 1..{MAX_WINDOW_DAYS}")
        if self.recent_days < 1 or self.min_span_days < 1 or self.min_usable_days < 1:
            raise ValueError("gate day counts must be at least 1")
        if not 0 < self.min_usable_fraction <= 1:
            raise ValueError("min_usable_fraction must be in (0, 1]")
        if self.adi_cutoff <= 0 or self.cv2_cutoff <= 0 or self.max_quantity <= 0:
            raise ValueError("cutoffs and max_quantity must be positive")

    def canonical(self) -> dict[str, Any]:
        """JSON-safe form for hashing: fractions and decimals as exact text."""
        return {
            "window_days": self.window_days,
            "min_span_days": self.min_span_days,
            "min_usable_days": self.min_usable_days,
            "min_usable_fraction": _frac(self.min_usable_fraction),
            "recent_days": self.recent_days,
            "adi_cutoff": decimal_str(self.adi_cutoff),
            "cv2_cutoff": decimal_str(self.cv2_cutoff),
            "pre_exposure_policy": self.pre_exposure_policy.value,
            "short_history_days": self.short_history_days,
            "few_demand_events": self.few_demand_events,
            "stockouts_undetectable_share": _frac(self.stockouts_undetectable_share),
            "discontinued_min_days": self.discontinued_min_days,
            "discontinued_interval_multiple": self.discontinued_interval_multiple,
            "max_quantity": decimal_str(self.max_quantity),
        }


def _frac(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def to_fraction(value: Decimal) -> Fraction:
    """Exact rational value of a finite Decimal (no rounding, no float)."""
    return Fraction(value)


@dataclass(frozen=True, slots=True)
class ModelConfig:
    """Thresholds of the model eligibility matrix and the baseline models (design 4.3).

    Placeholders (D-F1). Recorded in the config hash, so any change changes every hash.
    """

    # shared
    min_usable_fraction: Fraction = Fraction(1, 2)
    residual_min_pairs: int = 20
    # seasonal_naive
    seasonal_period: int = 7
    seasonal_extra_weeks: int = 2  # tries the k-th, (k+1)-th and (k+2)-th previous same weekday
    seasonal_naive_min_usable: int = 28
    seasonal_naive_min_positive: int = 1
    seasonal_naive_last_usable_within: int = 7
    # historical_mean
    historical_mean_window_days: int = 56
    historical_mean_min_usable: int = 14
    historical_mean_min_positive: int = 1
    historical_mean_last_usable_within: int = 7
    # naive
    naive_min_usable: int = 21
    naive_min_positive: int = 1
    naive_last_usable_within: int = 3

    def __post_init__(self) -> None:
        if self.seasonal_period < 1 or self.seasonal_extra_weeks < 0:
            raise ValueError("seasonal parameters must be positive")
        if self.residual_min_pairs < 1 or self.historical_mean_window_days < 1:
            raise ValueError("pair and window counts must be at least 1")
        if not 0 < self.min_usable_fraction <= 1:
            raise ValueError("min_usable_fraction must be in (0, 1]")

    def canonical(self) -> dict[str, Any]:
        return {
            "min_usable_fraction": _frac(self.min_usable_fraction),
            "residual_min_pairs": self.residual_min_pairs,
            "seasonal_period": self.seasonal_period,
            "seasonal_extra_weeks": self.seasonal_extra_weeks,
            "seasonal_naive_min_usable": self.seasonal_naive_min_usable,
            "seasonal_naive_min_positive": self.seasonal_naive_min_positive,
            "seasonal_naive_last_usable_within": self.seasonal_naive_last_usable_within,
            "historical_mean_window_days": self.historical_mean_window_days,
            "historical_mean_min_usable": self.historical_mean_min_usable,
            "historical_mean_min_positive": self.historical_mean_min_positive,
            "historical_mean_last_usable_within": self.historical_mean_last_usable_within,
            "naive_min_usable": self.naive_min_usable,
            "naive_min_positive": self.naive_min_positive,
            "naive_last_usable_within": self.naive_last_usable_within,
        }
