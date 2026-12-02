"""Cumulative demand windows by Monte Carlo on shared parameters (design 5.4; task 16).

For ``N`` paths: draw the model's uncertain parameters once per path, draw each target day
``h`` by inverse transform from its own stream ``("win", "day", h)``, and sum along the path.
Window ``k`` covers ``[origin + 1, origin + k]``; its quantiles are type-1 quantiles of the
``N`` path sums, never sums of daily quantiles (I-F10). Paths are shared across ``k``, so
quantiles are nondecreasing in ``k``, and a day's stream does not depend on ``H``, so a longer
horizon leaves earlier windows unchanged (I-F19). The window mean is the analytic sum of daily
means, not the Monte Carlo mean.

Quantities are summed as integers: whole units for discrete products, micro-units (1e-6)
otherwise, so sums are exact.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

import numpy as np
from numpy.typing import NDArray

from memreda.core.decimal import decimal_str
from memreda.forecasting.domain.quantiles import LEVELS, InvalidDistribution, fraction_to_decimal6

MC_PATHS = 10_000
METHOD = "mc_cumulative_samples"
MIN_TAIL_COUNT = 100  # level u is supported when N * min(u, 1 - u) >= 100 (design 5.4)
_MICRO = 10**6
_INT_LIMIT = 2**62  # a path sum must stay well inside int64


@dataclass(frozen=True, slots=True)
class WindowDistribution:
    days: int
    quantiles: tuple[Decimal, ...]
    mean: Fraction  # analytic: the sum of the daily means
    mc_paths: int
    dependence: str  # I-F17: how the days of the window depend on one another
    unsupported_levels: tuple[Fraction, ...] = ()
    method: str = METHOD

    @property
    def mean_decimal(self) -> Decimal:
        return fraction_to_decimal6(self.mean)

    def spec(self) -> dict[str, Any]:
        return {
            "days": self.days,
            "quantiles": [decimal_str(q) for q in self.quantiles],
            "mean": decimal_str(self.mean_decimal),
            "method": self.method,
            "mc_paths": self.mc_paths,
            "dependence": self.dependence,
            "unsupported_levels": [str(u) for u in self.unsupported_levels],
        }


def supported(level: Fraction, n: int) -> bool:
    return n * min(level, 1 - level) >= MIN_TAIL_COUNT


def windows_from_paths(
    daily: NDArray[np.int64],
    *,
    daily_means: list[Fraction],
    scale: int,
    dependence: str,
) -> tuple[WindowDistribution, ...]:
    """Windows ``k = 1..H`` from an ``N x H`` matrix of daily draws in integer units.

    ``scale`` is 1 for whole units and ``10**6`` for micro-units.
    """
    n, horizon = daily.shape
    if horizon != len(daily_means):
        raise InvalidDistribution("window_shape", "one daily mean per target day")
    if n < 1 or int(daily.min(initial=0)) < 0:
        raise InvalidDistribution("window_paths", "draws must be nonnegative")
    if int(daily.max(initial=0)) > _INT_LIMIT // max(horizon, 1):
        raise InvalidDistribution("numeric_range", "window sums would overflow")
    sums = np.cumsum(daily, axis=1)
    needed = [-((-u.numerator * n) // u.denominator) for u in LEVELS]  # ceil(u * N), exact
    unsupported = tuple(u for u in LEVELS if not supported(u, n))
    out: list[WindowDistribution] = []
    mean = Fraction(0)
    for k in range(1, horizon + 1):
        ordered = np.sort(sums[:, k - 1])
        values = [int(ordered[i - 1]) for i in needed]
        quantiles = tuple(Decimal(v) if scale == 1 else Decimal(v).scaleb(-6) for v in values)
        mean += daily_means[k - 1]
        out.append(WindowDistribution(k, quantiles, mean, n, dependence, unsupported))
    return tuple(out)


def to_units(values: NDArray[np.float64], *, discrete: bool) -> NDArray[np.int64]:
    """Draws as integers: whole units, or micro-units for continuous products."""
    if discrete:
        return np.rint(values).astype(np.int64)
    return np.rint(values * _MICRO).astype(np.int64)


def count_ppf(u: NDArray[np.float64], ppf: Any, cdf: Any, *params: Any) -> NDArray[np.float64]:
    """``min{k : F(k) >= u}`` per element, from a library ``ppf`` checked against ``cdf``.

    Library quantile functions can be one step off near jumps of the CDF (design 4.4.4:
    "verified against cdf, adjusted by at most a few steps"). More than 8 steps is an error.
    """
    y = np.asarray(ppf(u, *params), dtype=np.float64)
    if not np.all(np.isfinite(y)):
        raise InvalidDistribution("numeric_range", "non-finite window draw")
    for _ in range(8):
        down = (y > 0) & (np.asarray(cdf(y - 1, *params)) >= u)
        up = np.asarray(cdf(y, *params)) < u
        if not (down.any() or up.any()):
            return np.asarray(y, dtype=np.float64)
        y = y - down + up
    raise InvalidDistribution("numeric_error", "quantile adjustment did not converge")


TABLE_MAX_COLUMNS = 256  # above this a group uses the library quantile (count_ppf)
TABLE_TAIL = 1e-7  # the table reaches the (1 - 1e-7)-quantile of the highest-mean path


class TablePpf:
    """``Q_j(u) = min{k : F_j(k) >= u}`` for ``N`` paths, each with its own count law.

    ``log_pmf(k)`` returns an ``N x K`` matrix for the row vector ``k = 0..K-1``. The CDF
    table is built once and reused for every day that shares the paths' parameters. A draw
    beyond the table's last column (probability below 1e-7 per draw) uses ``fallback``.
    """

    def __init__(self, log_pmf: Any, columns: int, fallback: Any) -> None:
        k = np.arange(columns, dtype=np.float64)[None, :]
        self._cdf = np.cumsum(np.exp(log_pmf(k)), axis=1)
        self._fallback = fallback

    def __call__(self, u: NDArray[np.float64]) -> NDArray[np.float64]:
        y = (self._cdf < u[:, None]).sum(axis=1).astype(np.float64)
        beyond = y >= self._cdf.shape[1]
        if beyond.any():
            y[beyond] = self._fallback(u[beyond], beyond)
        return np.asarray(y, dtype=np.float64)
