"""The quantile grid ``q9-v1`` and exact helpers (design 5.2; I-F2, I-F3, I-F9).

Levels are exact fractions, so there is no tolerance in any comparison against a level.
``Q(u) = min{x : F(x) >= u}``; for an empirical distribution that is a value actually
observed (type 1, no interpolation).
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from itertools import pairwise

from memreda.forecasting.domain.config import QUANTILE_LEVELS

LEVELS: tuple[Fraction, ...] = QUANTILE_LEVELS
LEVEL_LABELS: tuple[str, ...] = (
    "0.01",
    "0.05",
    "0.10",
    "0.25",
    "0.50",
    "0.75",
    "0.90",
    "0.95",
    "0.99",
)
MEDIAN_INDEX = LEVELS.index(Fraction(1, 2))
DECIMAL_PLACES = 6

# Central intervals as (lower, upper) indexes into the grid, keyed by nominal coverage.
CENTRAL_INTERVALS: dict[str, tuple[int, int]] = {
    "50": (3, 5),
    "80": (2, 6),
    "90": (1, 7),
    "98": (0, 8),
}


class InvalidDistribution(ValueError):
    """A distribution or result broke the contract. ``code`` is stable."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def fraction_to_decimal6(value: Fraction) -> Decimal:
    """Exact rational to six decimal places, half-even, with no context involved."""
    scaled = round(value * 10**DECIMAL_PLACES)  # Fraction.__round__ is half-even
    digits = tuple(int(c) for c in str(abs(scaled)))
    return Decimal((1 if scaled < 0 else 0, digits, -DECIMAL_PLACES))


def tail_supported(level: Fraction, effective_n: int) -> bool:
    """A level ``p`` is supported by data only if ``n_eff >= 1 / min(p, 1 - p)`` (R9.5)."""
    tail = min(level, 1 - level)
    return effective_n * tail >= 1


def unsupported_levels(effective_n: int) -> tuple[str, ...]:
    return tuple(
        label
        for label, level in zip(LEVEL_LABELS, LEVELS, strict=True)
        if not tail_supported(level, effective_n)
    )


def check_quantiles(quantiles: tuple[Decimal, ...], *, is_discrete: bool) -> None:
    """Ordered, finite, nonnegative, and whole numbers for a discrete unit."""
    if len(quantiles) != len(LEVELS):
        raise InvalidDistribution("wrong_quantile_count", str(len(quantiles)))
    for value in quantiles:
        if not value.is_finite():
            raise InvalidDistribution("non_finite_quantile")
        if value < 0:
            raise InvalidDistribution("negative_quantile", str(value))
        if is_discrete and value != value.to_integral_value():
            raise InvalidDistribution("non_integer_quantile", str(value))
    for lower, upper in pairwise(quantiles):
        if lower > upper:
            raise InvalidDistribution("quantiles_not_ordered", f"{lower} > {upper}")
