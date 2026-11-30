"""Derivation checks V1-V4 for the ``negbin`` families (design 11.6, task 13).

V1-V3 are numerical identities, not statistics. V2's window oracle is checked against a
seeded simulation of the stated mechanism; its tolerance is derived in the test.
"""

from __future__ import annotations

import math
from decimal import Decimal
from fractions import Fraction
from typing import Any

import numpy as np
import pytest
from scipy import integrate, stats
from scipy.special import betaincinv, betaln

from memreda.core.random import CounterRandom
from memreda.core.random_np import uniform_array
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.families import (
    BetaNegativeBinomial,
    GammaPoissonNB,
    ZeroInflatedEmpirical,
    beta_nb_log_pmf_recurrence,
    distribution_from_spec,
)
from memreda.forecasting.domain.quantiles import InvalidDistribution

SIZES = Empirical.from_samples([Decimal(1), Decimal(2), Decimal(2), Decimal(7)])

GRID = [(r, a, b) for r in (0.5, 2.0, 12.0) for a in (3.5, 12.0, 80.0) for b in (0.5, 6.0, 40.0)]


def mixture_pmf(k: int, r: float, a: float, b: float) -> float:
    """Brute force: integrate scipy's ``NB(k; r, p)`` against the ``Beta(a, b)`` density.

    For ``b < 1`` (a pole at ``p = 1``) QAWS quadrature (``weight="alg"``) integrates
    ``f(p) p^(a-1) (1-p)^(b-1)`` with the endpoint behaviour handled exactly. Its moments lose
    precision for large exponents, so smooth densities use plain adaptive quadrature.
    """

    def nb(p: float) -> float:  # scipy gives NaN at the endpoints; the limits are exact
        if p <= 0.0:
            return 0.0
        if p >= 1.0:
            return 1.0 if k == 0 else 0.0
        return float(stats.nbinom.pmf(k, r, p))

    if a >= 1 and b >= 1:  # a smooth, bounded density: plain adaptive quadrature
        mode = (a - 1) / (a + b - 2) if a + b > 2 else 0.5
        value, error = integrate.quad(
            lambda p: nb(p) * float(stats.beta.pdf(p, a, b)),
            0.0,
            1.0,
            points=[mode],
            epsabs=1e-13,
            epsrel=1e-11,
            limit=200,
        )
        assert error < 1e-11  # the reference is accurate enough to judge 1e-10
        return float(value)
    scale = math.exp(-betaln(a, b))
    value, error = integrate.quad(  # b < 1: a pole at p = 1, handled by the QAWS weight
        nb,
        0.0,
        1.0,
        weight="alg",
        wvar=(a - 1, b - 1),
        epsabs=1e-13 / scale,  # 1e-13 on the pmf scale
        epsrel=1e-11,
        limit=200,
    )
    assert error * scale < 1e-11
    return float(value) * scale


@pytest.mark.parametrize(("r", "a", "b"), GRID)
def test_v1_the_pmf_equals_the_integrated_mixture(r: float, a: float, b: float) -> None:
    d = BetaNegativeBinomial(r, a, b)
    upper = int(d.quantile(Fraction(99, 100))) + 3
    for k in sorted({int(x) for x in np.linspace(0, upper, 15)}):
        assert abs(d.pmf(k) - mixture_pmf(k, r, a, b)) < 1e-10, k


def pmf_moments(d: BetaNegativeBinomial | GammaPoissonNB) -> tuple[float, float, float]:
    """Mean, variance and total mass by summing the pmf far into the tail."""
    k = np.arange(0, 20_000, dtype=np.float64)
    pmf = np.exp(d.log_pmf(k))
    mass = math.fsum(pmf)
    mean = math.fsum(k * pmf)
    return mean, math.fsum((k - mean) ** 2 * pmf), mass


@pytest.mark.parametrize(("r", "a", "b"), [g for g in GRID if g[1] > 10])
def test_v2_mean_and_variance_formulas_equal_sums_over_the_pmf(
    r: float, a: float, b: float
) -> None:
    # a > 10 so the tail beyond 20,000 is negligible: P(Y > k) decays like k^-a
    d = BetaNegativeBinomial(r, a, b)
    mean, variance, mass = pmf_moments(d)
    assert mass == pytest.approx(1.0, abs=1e-12)
    assert mean == pytest.approx(d.mean_float(), rel=1e-10)
    assert variance == pytest.approx(d.variance_float(), rel=1e-8)


def test_v2_the_gamma_poisson_moments_equal_sums_over_the_pmf() -> None:
    d = GammaPoissonNB(3.5, 0.4)
    mean, variance, mass = pmf_moments(d)
    assert mass == pytest.approx(1.0, abs=1e-12)
    assert mean == pytest.approx(d.mean_float(), rel=1e-12)
    assert variance == pytest.approx(d.variance_float(), rel=1e-10)


def window_oracle(n: int, r: float, a: float, b: float) -> tuple[float, float]:
    """Design 5.4: ``n`` days sharing one ``p ~ Beta(a, b)``, each ``NB(r, p)`` given ``p``."""
    mean = n * r * b / (a - 1)
    var = n * r * b * (a + b - 1) / ((a - 1) * (a - 2)) + n**2 * r**2 * b * (a + b - 1) / (
        (a - 1) ** 2 * (a - 2)
    )
    return mean, var


def test_v2_the_window_oracle_equals_a_simulation_of_the_stated_mechanism() -> None:
    """One shared ``p`` per path, seven days ``NB(r, p)`` given ``p``, summed on the path.

    Tolerance: 4 standard errors. The mean's SE is ``sqrt(Var / N)``. The sample variance's
    SE is ``sqrt((m4 - s^4) / N)`` with the sample fourth central moment ``m4``. The seed is
    fixed, so the test is deterministic; 4 SE would fail by chance with probability ~6e-5.
    """
    r, a, b, days, paths = 3.0, 12.0, 20.0, 7, 100_000
    root = CounterRandom(20260601)
    p = betaincinv(a, b, uniform_array(root.spawn("win", "level", 0), 0, paths))
    p = np.clip(p, 1e-12, 1 - 1e-12)
    total = np.zeros(paths)
    for h in range(1, days + 1):
        u = uniform_array(root.spawn("win", "day", h), 0, paths)
        total += stats.nbinom.ppf(u, r, p)
    mean, var = window_oracle(days, r, a, b)
    sample_mean = float(total.mean())
    sample_var = float(total.var(ddof=1))
    m4 = float(((total - sample_mean) ** 4).mean())
    assert abs(sample_mean - mean) < 4 * math.sqrt(var / paths)
    assert abs(sample_var - var) < 4 * math.sqrt((m4 - sample_var**2) / paths)
    # not vacuous: independent days (no shared p) give a clearly smaller variance
    one_day = BetaNegativeBinomial(r, a, b).variance_float()
    assert var - days * one_day > 8 * math.sqrt((m4 - sample_var**2) / paths)


@pytest.mark.parametrize(("r", "a", "b"), GRID)
def test_v3_the_log_pmf_recurrence_equals_the_direct_gammaln_expression(
    r: float, a: float, b: float
) -> None:
    n = 2_000
    direct = BetaNegativeBinomial(r, a, b).log_pmf(np.arange(n, dtype=np.float64))
    recurrence = beta_nb_log_pmf_recurrence(r, a, b, n)
    # both are log-scale values of size up to ~1e3; agreement to 1e-9 absolute is a few
    # thousand ulps, the accumulated rounding of 2,000 recurrence steps
    assert np.max(np.abs(direct - recurrence)) < 1e-9


@pytest.mark.parametrize(("w", "b"), [(5.0, 3.5), (20.0, 40.5), (60.0, 300.5)])
def test_v4_beta_nb_with_huge_r_matches_the_gamma_poisson_branch(w: float, b: float) -> None:
    """At ``r = 1e6``, ``BetaNB(r, r W, b)`` approaches ``Gamma-Poisson(shape b, rate W)``
    (design 4.4.4, the branch switch). The gap is O(1/r); 1e-5 on the CDF allows that."""
    r = 1e6
    beta_nb, limit = BetaNegativeBinomial(r, r * w, b), GammaPoissonNB(b, w)
    k = np.arange(0, 400, dtype=np.float64)
    gap = np.abs(np.cumsum(np.exp(beta_nb.log_pmf(k))) - np.cumsum(np.exp(limit.log_pmf(k))))
    assert float(gap.max()) < 1e-5
    assert beta_nb.mean_float() == pytest.approx(limit.mean_float(), rel=1e-5)
    assert beta_nb.variance_float() == pytest.approx(limit.variance_float(), rel=1e-5)
    assert beta_nb.quantiles() == limit.quantiles()


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda: BetaNegativeBinomial(2.0, 2.0, 5.0), "heavy_tail"),  # a <= 2: infinite variance
        (lambda: BetaNegativeBinomial(0.0, 5.0, 5.0), "invalid_parameter"),
        (lambda: BetaNegativeBinomial(1.0, 5.0, math.nan), "invalid_parameter"),
        (lambda: BetaNegativeBinomial(1e6, 3.0, 1e6), "numeric_range"),  # mean 5e11
        (lambda: GammaPoissonNB(1.0, math.inf), "invalid_parameter"),
        (lambda: GammaPoissonNB(1e10, 1.0), "numeric_range"),
        (lambda: ZeroInflatedEmpirical(Fraction(0), SIZES), "invalid_parameter"),
        (lambda: ZeroInflatedEmpirical(Fraction(3, 2), SIZES), "invalid_parameter"),
        (
            lambda: ZeroInflatedEmpirical(Fraction(1, 2), Empirical((Decimal(0),), (1,))),
            "invalid_support",
        ),
        (
            lambda: distribution_from_spec({"family": "gamma_poisson_nb", "shape": "x"}),
            "malformed_spec",
        ),
        (lambda: distribution_from_spec({"family": "poisson"}), "unknown_family"),
    ],
)
def test_invalid_families_are_refused_with_a_stable_code(make: Any, code: str) -> None:
    with pytest.raises(InvalidDistribution) as caught:
        make()
    assert caught.value.code == code


def test_count_families_refuse_level_one_and_read_the_cdf_at_whole_units() -> None:
    d = GammaPoissonNB(2.0, 1.0)
    with pytest.raises(ValueError, match="level"):
        d.quantile(Fraction(1))
    assert d.cdf(Decimal("-0.5")) == 0
    assert d.cdf(Decimal("2.7")) == d.cdf(Decimal(2))
    assert float(d.cdf(Decimal(0))) == pytest.approx(0.25)  # p**shape with p = 1/2
    far = d.cdf(Decimal(100_000))  # beyond the stored table: extended, not guessed
    assert far == pytest.approx(1.0)


def test_a_quantile_beyond_the_stored_table_extends_the_same_table() -> None:
    d = BetaNegativeBinomial(1.0, 2.5, 3.0)  # heavy tail: q(0.999) is far past q(0.99)
    high = d.quantile(Fraction(999, 1000))
    assert high > d.quantile(Fraction(99, 100))
    assert d.cdf(high) >= Fraction(999, 1000) - Fraction(1, 10**12)


def test_the_zero_inflated_family_matches_its_mixture_formulas() -> None:
    d = ZeroInflatedEmpirical(Fraction(1, 4), SIZES)  # sizes 1, 2, 2, 7
    assert d.cdf(Decimal(0)) == Fraction(3, 4)
    assert d.quantile(Fraction(3, 4)) == 0
    assert d.quantile(Fraction(3, 4) + Fraction(1, 10**9)) == 1
    mu, var_g = SIZES.mean_exact(), SIZES.variance_exact()
    assert d.mean_exact() == Fraction(1, 4) * mu
    assert d.variance_exact() == Fraction(1, 4) * var_g + Fraction(3, 16) * mu * mu
