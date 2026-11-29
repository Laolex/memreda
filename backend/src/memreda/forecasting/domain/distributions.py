"""Predictive distribution families (design 4.4, 5.1).

Task 4 needs one family: a finite mixture with integer weights, ``Empirical``. Baseline
models build it from observed values and observed residuals, so every quantile is a value
the data could have produced. All arithmetic is exact (Decimal values, integer counts,
Fraction levels).

Derived quantities (cumulative counts, the nine grid quantiles, the exact mean) are computed
once when the distribution is built, so reading them is free. A profile of a 20-product preview
showed they were otherwise recomputed many times per forecast.

Later tasks add ``BetaNegativeBinomial`` and a zero-inflated family behind the same interface.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from itertools import accumulate
from typing import Any, Protocol

from memreda.core.decimal import decimal_str
from memreda.forecasting.domain.quantiles import (
    LEVELS,
    InvalidDistribution,
    fraction_to_decimal6,
)

_MICRO = 10**6  # quantities have at most six decimal places (numeric(24, 6))


class Distribution(Protocol):
    """What the rest of the system may ask of a predictive distribution."""

    def quantile(self, level: Fraction) -> Decimal: ...
    def cdf(self, x: Decimal) -> Fraction: ...
    def mean_exact(self) -> Fraction: ...
    def spec(self) -> dict[str, Any]: ...


def _exact_mean(values: tuple[Decimal, ...], counts: tuple[int, ...], total: int) -> Fraction:
    """``sum(v * c) / total`` with one Fraction at the end when every value has <= 6 decimals.

    ``Decimal.as_integer_ratio`` is exact and context-free. Values with more decimals (not
    expected: quantities are stored with six) fall back to exact Fraction arithmetic.
    """
    scaled_sum = 0
    for value, count in zip(values, counts, strict=True):
        numerator, denominator = value.as_integer_ratio()
        if _MICRO % denominator:
            weighted = sum(
                (Fraction(v) * c for v, c in zip(values, counts, strict=True)), Fraction(0)
            )
            return weighted / total
        scaled_sum += numerator * (_MICRO // denominator) * count
    return Fraction(scaled_sum, total * _MICRO)


@dataclass(frozen=True, slots=True)
class Empirical:
    """``P(Y = values[i]) = counts[i] / sum(counts)``, values strictly increasing and >= 0."""

    values: tuple[Decimal, ...]
    counts: tuple[int, ...]
    _cumulative: tuple[int, ...] = field(init=False, repr=False, compare=False)
    _mean: Fraction = field(init=False, repr=False, compare=False)
    _quantiles: tuple[Decimal, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.values or len(self.values) != len(self.counts):
            raise InvalidDistribution("empty_or_mismatched_empirical")
        if any(c < 1 for c in self.counts):
            raise InvalidDistribution("nonpositive_count")
        if any(not v.is_finite() or v < 0 for v in self.values):
            raise InvalidDistribution("invalid_support")
        if any(a >= b for a, b in zip(self.values, self.values[1:], strict=False)):
            raise InvalidDistribution("support_not_increasing")
        cumulative = tuple(accumulate(self.counts))
        object.__setattr__(self, "_cumulative", cumulative)
        object.__setattr__(self, "_mean", _exact_mean(self.values, self.counts, cumulative[-1]))
        object.__setattr__(self, "_quantiles", tuple(self._locate(level) for level in LEVELS))

    @classmethod
    def from_samples(cls, samples: Iterable[Decimal]) -> Empirical:
        counted = Counter(samples)
        if not counted:
            raise InvalidDistribution("no_samples")
        ordered = sorted(counted)
        return cls(tuple(ordered), tuple(counted[v] for v in ordered))

    @property
    def total(self) -> int:
        return self._cumulative[-1]

    def _locate(self, level: Fraction) -> Decimal:
        """Smallest value ``x`` with ``F(x) >= level``, exact: ``cum >= ceil(level * total)``."""
        needed = -((-level.numerator * self._cumulative[-1]) // level.denominator)
        return self.values[bisect_left(self._cumulative, needed)]

    def quantile(self, level: Fraction) -> Decimal:
        """``min{x : F(x) >= level}`` in exact arithmetic. ``0 < level <= 1``."""
        if not 0 < level <= 1:
            raise ValueError("level must be in (0, 1]")
        return self._locate(level)

    def cdf(self, x: Decimal) -> Fraction:
        """``P(Y <= x)``."""
        below = sum(c for v, c in zip(self.values, self.counts, strict=True) if v <= x)
        return Fraction(below, self.total)

    def mean_exact(self) -> Fraction:
        return self._mean

    def mean(self) -> Decimal:
        return fraction_to_decimal6(self._mean)

    def variance_exact(self) -> Fraction:
        mean = self._mean
        second = sum(
            (Fraction(v) ** 2 * c for v, c in zip(self.values, self.counts, strict=True)),
            Fraction(0),
        )
        return second / self.total - mean * mean

    def quantiles(self) -> tuple[Decimal, ...]:
        return self._quantiles

    def spec(self) -> dict[str, Any]:
        return {
            "family": "empirical",
            "values": [decimal_str(v) for v in self.values],
            "counts": list(self.counts),
        }


def distribution_from_spec(spec: dict[str, Any]) -> Empirical:
    """Rebuild a distribution from its stored spec, so its CDF can be recomputed (R9.6)."""
    if spec.get("family") != "empirical":
        raise InvalidDistribution("unknown_family", str(spec.get("family")))
    try:
        values = tuple(Decimal(str(v)) for v in spec["values"])
        counts = tuple(int(c) for c in spec["counts"])
    except (KeyError, ValueError, ArithmeticError) as exc:
        raise InvalidDistribution("malformed_spec") from exc
    return Empirical(values, counts)
