"""Forecast configuration. Every default is an unvalidated placeholder (D-F1, R20.3).

The config is part of the config hash, so changing any default changes every hash that
depends on it. Decimals are written as exact text, never as JSON numbers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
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
    # negbin (design 4.4.4)
    negbin_min_usable: int = 28
    negbin_min_positive: int = 10
    negbin_last_usable_within: int = 7
    negbin_half_life_days: int = 28  # H_l of the exponential weights, calendar days
    negbin_weekday_min_usable: int = 8  # per weekday, for seven groups instead of one
    negbin_phi_max: Fraction = Fraction(10)
    negbin_variant: str = "posterior"  # "posterior" (Beta-NB) or "plugin" (Plan B)
    # tsb_empirical (design 4.4.5); smoothing constants are placeholders (D-F1)
    tsb_min_usable: int = 14
    tsb_min_positive: int = 3
    tsb_last_usable_within: int = 7
    tsb_alpha: Fraction = Fraction(1, 20)  # occurrence: weight (1 - alpha)^(calendar days)
    tsb_beta: Fraction = Fraction(1, 10)  # sizes: weight (1 - beta)^(rank among sale days)
    tsb_prior_a: Fraction = Fraction(1, 2)  # occurrence prior Beta(a, b)
    tsb_prior_b: Fraction = Fraction(1, 2)
    tsb_max_sizes: int = 50  # K: the most recent positive sizes kept
    tsb_few_events: int = 10  # fewer positive days than this: few_demand_events
    # cumulative windows (design 5.4); evaluation turns them off because it scores days only
    windows: bool = True

    def __post_init__(self) -> None:
        if self.seasonal_period < 1 or self.seasonal_extra_weeks < 0:
            raise ValueError("seasonal parameters must be positive")
        if self.residual_min_pairs < 1 or self.historical_mean_window_days < 1:
            raise ValueError("pair and window counts must be at least 1")
        if not 0 < self.min_usable_fraction <= 1:
            raise ValueError("min_usable_fraction must be in (0, 1]")
        if self.negbin_half_life_days < 1 or self.negbin_weekday_min_usable < 2:
            raise ValueError("negbin half-life must be >= 1 day and weekday minimum >= 2")
        if self.negbin_phi_max <= 0:
            raise ValueError("negbin_phi_max must be > 0")
        if self.negbin_variant not in {"posterior", "plugin"}:
            raise ValueError("negbin_variant must be 'posterior' or 'plugin'")
        if not (0 < self.tsb_alpha < 1 and 0 < self.tsb_beta < 1):
            raise ValueError("tsb_alpha and tsb_beta must be in (0, 1)")
        if self.tsb_prior_a <= 0 or self.tsb_prior_b <= 0 or self.tsb_max_sizes < 1:
            raise ValueError("the tsb prior must be proper and tsb_max_sizes >= 1")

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
            "negbin_min_usable": self.negbin_min_usable,
            "negbin_min_positive": self.negbin_min_positive,
            "negbin_last_usable_within": self.negbin_last_usable_within,
            "negbin_half_life_days": self.negbin_half_life_days,
            "negbin_weekday_min_usable": self.negbin_weekday_min_usable,
            "negbin_phi_max": _frac(self.negbin_phi_max),
            "negbin_variant": self.negbin_variant,
            "tsb_min_usable": self.tsb_min_usable,
            "tsb_min_positive": self.tsb_min_positive,
            "tsb_last_usable_within": self.tsb_last_usable_within,
            "tsb_alpha": _frac(self.tsb_alpha),
            "tsb_beta": _frac(self.tsb_beta),
            "tsb_prior_a": _frac(self.tsb_prior_a),
            "tsb_prior_b": _frac(self.tsb_prior_b),
            "tsb_max_sizes": self.tsb_max_sizes,
            "tsb_few_events": self.tsb_few_events,
            "windows": self.windows,
        }


class InvalidConfigDocument(ValueError):
    """A stored configuration document that does not describe this code's configuration."""


def _parse(value: Any, default: Any) -> Any:
    """One canonical value, read back by the type of the field's default (exact, no float)."""
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise TypeError("bool")
        return value
    if isinstance(default, StrEnum):
        return type(default)(value)
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("int")
        return value
    if isinstance(default, Fraction):
        num, _, den = str(value).partition("/")
        return Fraction(int(num), int(den))
    if isinstance(default, Decimal):
        if not isinstance(value, str):
            raise TypeError("decimal text")
        return Decimal(value)
    if isinstance(default, str):
        if not isinstance(value, str):
            raise TypeError("str")
        return value
    raise TypeError(type(default).__name__)


def config_from_canonical[C: (ForecastConfig, ModelConfig)](
    cls: type[C], doc: Mapping[str, Any]
) -> C:
    """The configuration a stored run used, from its canonical document (for replay).

    Every field must be present and nothing else; the result must reproduce the document
    exactly, or the run could not be replayed with the configuration it was computed with.
    """
    template = cls()
    names = [f.name for f in fields(cls)]
    if set(doc) != set(names):
        missing, extra = sorted(set(names) - set(doc)), sorted(set(doc) - set(names))
        raise InvalidConfigDocument(f"{cls.__name__}: missing {missing}, unknown {extra}")
    try:
        built = cls(**{n: _parse(doc[n], getattr(template, n)) for n in names})
    except (TypeError, ValueError, ArithmeticError, ZeroDivisionError) as exc:
        raise InvalidConfigDocument(f"{cls.__name__}: {type(exc).__name__}") from None
    if built.canonical() != dict(doc):
        raise InvalidConfigDocument(f"{cls.__name__}: the document does not round-trip exactly")
    return built
