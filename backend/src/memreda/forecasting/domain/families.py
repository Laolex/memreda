"""Parametric and zero-inflated predictive families (design 4.4.4, 4.4.5, 5.2, 5.5; task 13).

* ``BetaNegativeBinomial(r, a, b)``: the ``negbin`` posterior predictive.
* ``GammaPoissonNB(shape, rate)``: a negative binomial written as a Poisson whose rate is
  ``Gamma(shape, rate)``. It is the ``negbin`` Gamma-Poisson limit (``shape = A_g``,
  ``rate = W_g``) and the plug-in NB2 of Plan B (``shape = 1/phi``, ``rate = shape / m``).
* ``ZeroInflatedEmpirical(occurrence, sizes)``: the ``tsb_empirical`` daily marginal.

Count families are on ``{0, 1, 2, ...}``. Their CDF is accumulated from the log-pmf in fixed
chunks, so a longer table always starts with the same values, and quantiles are
``Q(u) = min{k : F(k) >= u - 1e-12}`` on that table: ``F(Q(u)) >= u - 1e-12`` and
``F(Q(u) - 1) < u - 1e-12`` hold by construction (the tolerance absorbs summation error,
design 5.2). Their ``cdf`` and ``mean_exact`` return the exact value of the float64 result as
a ``Fraction``; they are not exact rationals like ``Empirical``'s.

A family raises ``InvalidDistribution`` with a stable code; the model turns it into a typed
failure (``heavy_tail``, ``numeric_range``). Nothing here returns NaN (I-F13).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.special import betaln, gammaln

from memreda.forecasting.domain.distributions import Empirical, empirical_from_spec
from memreda.forecasting.domain.quantiles import LEVELS, InvalidDistribution, fraction_to_decimal6

QUANTILE_TOLERANCE = 1e-12
TAIL_LEVEL = 0.99 + 1e-9  # the table built up front reaches the top grid level
SUPPORT_LIMIT = 10_000_000  # a support search beyond this is numeric_range (design 5.5)
MEAN_LIMIT = 1e9
MAX_LEVEL = 1 - 1e-9  # unbounded support: Q(1) does not exist
_CHUNK = 4096

LogPmf = Callable[[NDArray[np.float64]], NDArray[np.float64]]


def _cdf_table(
    log_pmf: LogPmf, *, level: float | None = None, index: int | None = None
) -> NDArray[np.float64]:
    """``F(0), F(1), ...`` until ``F >= level - tol`` or ``index`` is included.

    Chunks always start at multiples of ``_CHUNK`` and carry the running total, so every
    table is a prefix of every longer one.
    """
    parts: list[NDArray[np.float64]] = []
    carry = 0.0
    start = 0
    # Underflow to 0 is harmless far in the tail; any other floating-point fault is raised.
    with np.errstate(over="raise", invalid="raise", divide="raise", under="ignore"):
        while True:
            if start >= SUPPORT_LIMIT:
                raise InvalidDistribution("numeric_range", "support search beyond 1e7")
            ks = np.arange(start, start + _CHUNK, dtype=np.float64)
            try:
                pmf = np.exp(log_pmf(ks))
            except FloatingPointError as exc:
                raise InvalidDistribution("numeric_error", str(exc)) from exc
            if not np.all(np.isfinite(pmf)):
                raise InvalidDistribution("numeric_error", "non-finite pmf")
            chunk = np.minimum(carry + np.cumsum(pmf), 1.0)
            parts.append(chunk)
            carry = float(chunk[-1])
            start += _CHUNK
            if level is not None and carry >= level - QUANTILE_TOLERANCE:
                break
            if index is not None and start > index:
                break
    return np.concatenate(parts)


class _CountFamily:
    """Shared behaviour of count families. Subclasses set ``_cdf`` and ``_quantiles``."""

    __slots__ = ()
    _cdf: NDArray[np.float64]
    _quantiles: tuple[Decimal, ...]

    def log_pmf(self, k: NDArray[np.float64]) -> NDArray[np.float64]:
        raise NotImplementedError

    def mean_float(self) -> float:
        raise NotImplementedError

    def variance_float(self) -> float:
        raise NotImplementedError

    def _build(self) -> None:
        if not math.isfinite(self.mean_float()) or self.mean_float() > MEAN_LIMIT:
            raise InvalidDistribution("numeric_range", "mean above 1e9")
        object.__setattr__(self, "_cdf", _cdf_table(self.log_pmf, level=TAIL_LEVEL))
        object.__setattr__(self, "_quantiles", tuple(self.quantile(p) for p in LEVELS))

    def quantile(self, level: Fraction) -> Decimal:
        """``min{k : F(k) >= level - 1e-12}``, an integer. ``0 < level <= 1 - 1e-9``."""
        if not 0 < level <= Fraction(MAX_LEVEL):
            raise ValueError("level must be in (0, 1 - 1e-9] for an unbounded count family")
        target = float(level) - QUANTILE_TOLERANCE
        table = self._cdf
        if table[-1] < target:
            table = _cdf_table(self.log_pmf, level=float(level))
        return Decimal(int(np.searchsorted(table, target, side="left")))

    def cdf(self, x: Decimal) -> Fraction:
        """``P(Y <= x)``: ``F(floor(x))``, 0 below 0."""
        if x < 0:
            return Fraction(0)
        k = int(x.to_integral_value(rounding="ROUND_FLOOR"))
        table = self._cdf if k < len(self._cdf) else _cdf_table(self.log_pmf, index=k)
        return Fraction(float(table[k]))

    def pmf(self, k: int) -> float:
        return float(np.exp(self.log_pmf(np.array([float(k)]))[0]))

    def mean_exact(self) -> Fraction:
        return Fraction(self.mean_float())

    def mean(self) -> Decimal:
        return fraction_to_decimal6(self.mean_exact())

    def quantiles(self) -> tuple[Decimal, ...]:
        return self._quantiles


def _require_positive(**values: float) -> None:
    for name, value in values.items():
        if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            raise InvalidDistribution("invalid_parameter", f"{name} must be finite and > 0")


def _hex(value: float) -> str:
    return float.hex(value)  # exact round trip, no decimal rounding


def _unhex(spec: dict[str, Any], name: str) -> float:
    try:
        return float.fromhex(str(spec[name]))
    except (KeyError, ValueError) as exc:
        raise InvalidDistribution("malformed_spec", name) from exc


@dataclass(frozen=True, slots=True)
class BetaNegativeBinomial(_CountFamily):
    """``y | p ~ NB(r, p)``, ``p ~ Beta(a, b)`` (design 4.4.4, step 5).

    ``P(k) = Gamma(k + r) / (Gamma(r) k!) * B(a + r, b + k) / B(a, b)``. ``a > 2`` is required:
    at ``a <= 2`` the variance is infinite and no forecast is issued (``heavy_tail``).
    """

    r: float
    a: float
    b: float
    _cdf: NDArray[np.float64] = field(init=False, repr=False, compare=False)
    _quantiles: tuple[Decimal, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _require_positive(r=self.r, a=self.a, b=self.b)
        if self.a <= 2:
            raise InvalidDistribution("heavy_tail", "a <= 2: the predictive variance is infinite")
        self._build()

    def log_pmf(self, k: NDArray[np.float64]) -> NDArray[np.float64]:
        r, a, b = self.r, self.a, self.b
        return np.asarray(
            gammaln(k + r) - gammaln(r) - gammaln(k + 1) + betaln(a + r, b + k) - betaln(a, b),
            dtype=np.float64,
        )

    def mean_float(self) -> float:
        return self.r * self.b / (self.a - 1)

    def variance_float(self) -> float:
        r, a, b = self.r, self.a, self.b
        return r * b * (a + b - 1) * (a + r - 1) / ((a - 1) ** 2 * (a - 2))

    def spec(self) -> dict[str, Any]:
        return {
            "family": "beta_negative_binomial",
            "r": _hex(self.r),
            "a": _hex(self.a),
            "b": _hex(self.b),
        }


def beta_nb_log_pmf_recurrence(r: float, a: float, b: float, n: int) -> NDArray[np.float64]:
    """``log P(0..n-1)`` from ``log P(0) = betaln(a + r, b) - betaln(a, b)`` and
    ``P(k+1)/P(k) = (k + r)(b + k) / ((k + 1)(a + r + b + k))`` (design 4.4.4; check V3)."""
    k = np.arange(n - 1, dtype=np.float64)
    steps = np.log(k + r) + np.log(b + k) - np.log(k + 1) - np.log(a + r + b + k)
    log_p0 = float(betaln(a + r, b) - betaln(a, b))
    return np.concatenate(([log_p0], log_p0 + np.cumsum(steps)))


@dataclass(frozen=True, slots=True)
class GammaPoissonNB(_CountFamily):
    """``y | lambda ~ Poisson(lambda)``, ``lambda ~ Gamma(shape, rate)``: ``NB(shape, p)`` with
    ``p = rate / (rate + 1)``. Mean ``shape / rate``, variance ``mean * (1 + 1 / rate)``."""

    shape: float
    rate: float
    _cdf: NDArray[np.float64] = field(init=False, repr=False, compare=False)
    _quantiles: tuple[Decimal, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _require_positive(shape=self.shape, rate=self.rate)
        self._build()

    @classmethod
    def from_mean_dispersion(cls, mean: float, phi: float) -> GammaPoissonNB:
        """The NB2 with ``E = mean`` and ``Var = mean + phi * mean**2`` (Plan B), ``phi > 0``."""
        _require_positive(mean=mean, phi=phi)
        return cls(1 / phi, 1 / (phi * mean))

    def log_pmf(self, k: NDArray[np.float64]) -> NDArray[np.float64]:
        shape, rate = self.shape, self.rate
        log_p, log_q = -math.log1p(1 / rate), -math.log1p(rate)  # log p, log(1 - p)
        return np.asarray(
            gammaln(k + shape) - gammaln(shape) - gammaln(k + 1) + shape * log_p + k * log_q,
            dtype=np.float64,
        )

    def mean_float(self) -> float:
        return self.shape / self.rate

    def variance_float(self) -> float:
        return self.shape / self.rate * (1 + 1 / self.rate)

    def spec(self) -> dict[str, Any]:
        return {"family": "gamma_poisson_nb", "shape": _hex(self.shape), "rate": _hex(self.rate)}


@dataclass(frozen=True, slots=True)
class ZeroInflatedEmpirical:
    """``P(Y = 0) = 1 - occurrence``; otherwise ``Y`` follows ``sizes`` (design 4.4.5).

    ``sizes`` has positive support only. Exact: ``occurrence`` is a ``Fraction`` and
    ``Q(u) = 0`` for ``u <= 1 - occurrence``, else ``sizes.quantile((u - (1 - occ)) / occ)``.
    """

    occurrence: Fraction
    sizes: Empirical
    _quantiles: tuple[Decimal, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.occurrence, Fraction) or not 0 < self.occurrence <= 1:
            raise InvalidDistribution(
                "invalid_parameter", "occurrence must be a Fraction in (0, 1]"
            )
        if self.sizes.values[0] <= 0:
            raise InvalidDistribution("invalid_support", "sizes must be positive")
        object.__setattr__(self, "_quantiles", tuple(self.quantile(p) for p in LEVELS))

    def quantile(self, level: Fraction) -> Decimal:
        if not 0 < level <= 1:
            raise ValueError("level must be in (0, 1]")
        zero_mass = 1 - self.occurrence
        if level <= zero_mass:
            return Decimal(0)
        return self.sizes.quantile((level - zero_mass) / self.occurrence)

    def cdf(self, x: Decimal) -> Fraction:
        if x < 0:
            return Fraction(0)
        return 1 - self.occurrence + self.occurrence * self.sizes.cdf(x)

    def mean_exact(self) -> Fraction:
        return self.occurrence * self.sizes.mean_exact()

    def mean(self) -> Decimal:
        return fraction_to_decimal6(self.mean_exact())

    def variance_exact(self) -> Fraction:
        p, mu = self.occurrence, self.sizes.mean_exact()
        return p * self.sizes.variance_exact() + p * (1 - p) * mu * mu

    def quantiles(self) -> tuple[Decimal, ...]:
        return self._quantiles

    def spec(self) -> dict[str, Any]:
        p = self.occurrence
        return {
            "family": "zero_inflated_empirical",
            "occurrence": f"{p.numerator}/{p.denominator}",
            "sizes": self.sizes.spec(),
        }


AnyDistribution = Empirical | BetaNegativeBinomial | GammaPoissonNB | ZeroInflatedEmpirical


def distribution_from_spec(spec: dict[str, Any]) -> AnyDistribution:
    """Rebuild any family from its stored spec, so its CDF can be recomputed (R9.6)."""
    family = spec.get("family")
    if family == "empirical":
        return empirical_from_spec(spec)
    if family == "beta_negative_binomial":
        return BetaNegativeBinomial(_unhex(spec, "r"), _unhex(spec, "a"), _unhex(spec, "b"))
    if family == "gamma_poisson_nb":
        return GammaPoissonNB(_unhex(spec, "shape"), _unhex(spec, "rate"))
    if family == "zero_inflated_empirical":
        try:
            occurrence = Fraction(str(spec["occurrence"]))
            sizes = spec["sizes"]
        except (KeyError, ValueError, ZeroDivisionError) as exc:
            raise InvalidDistribution("malformed_spec", "occurrence") from exc
        if not isinstance(sizes, dict):
            raise InvalidDistribution("malformed_spec", "sizes")
        return ZeroInflatedEmpirical(occurrence, empirical_from_spec(sizes))
    raise InvalidDistribution("unknown_family", str(family))
