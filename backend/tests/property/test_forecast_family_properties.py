"""CDF-definition and contract properties of every predictive family (task 13).

``Q(u) = min{x : F(x) >= u}``: ``F(Q(u)) >= u`` and ``F(x) < u`` just below ``Q(u)``. Count
families use the stated tolerance of 1e-12 on float CDFs; the zero-inflated family is exact.
"""

from __future__ import annotations

import itertools
import math
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.families import (
    QUANTILE_TOLERANCE,
    BetaNegativeBinomial,
    GammaPoissonNB,
    ZeroInflatedEmpirical,
    distribution_from_spec,
)
from memreda.forecasting.domain.quantiles import LEVELS, InvalidDistribution

TOL = Fraction(QUANTILE_TOLERANCE)
levels = st.one_of(
    st.sampled_from(LEVELS),
    st.fractions(min_value=Fraction(1, 10**6), max_value=Fraction(999, 1000)),
).filter(lambda u: u > 0)


@st.composite
def beta_nbs(draw: st.DrawFn) -> BetaNegativeBinomial:
    r = draw(st.floats(0.05, 60.0))
    a = draw(st.floats(2.05, 400.0))
    b = draw(st.floats(0.05, 400.0))
    assume(r * b / (a - 1) < 5_000)  # keeps the table short enough for a property test
    return BetaNegativeBinomial(r, a, b)


@st.composite
def gamma_poissons(draw: st.DrawFn) -> GammaPoissonNB:
    shape = draw(st.floats(0.05, 500.0))
    rate = draw(st.floats(0.01, 500.0))
    assume(shape / rate < 5_000)
    return GammaPoissonNB(shape, rate)


count_families = st.one_of(beta_nbs(), gamma_poissons())


@st.composite
def zero_inflated(draw: st.DrawFn) -> ZeroInflatedEmpirical:
    sizes = draw(
        st.lists(
            st.decimals(min_value=Decimal("0.001"), max_value=Decimal(500), places=3),
            min_size=1,
            max_size=30,
        )
    )
    occurrence = draw(st.fractions(min_value=Fraction(1, 1000), max_value=1).filter(bool))
    return ZeroInflatedEmpirical(occurrence, Empirical.from_samples(sizes))


@pytest.mark.invariant("I-F2")
@given(d=count_families, u=levels)
def test_count_quantiles_follow_the_cdf_definition(
    d: BetaNegativeBinomial | GammaPoissonNB, u: Fraction
) -> None:
    q = d.quantile(u)
    assert q == q.to_integral_value()
    assert d.cdf(q) >= u - TOL
    if q > 0:
        assert d.cdf(q - 1) < u - TOL


@pytest.mark.invariant("I-F2")
@given(d=zero_inflated(), u=levels)
def test_zero_inflated_quantiles_follow_the_cdf_definition_exactly(
    d: ZeroInflatedEmpirical, u: Fraction
) -> None:
    q = d.quantile(u)
    assert d.cdf(q) >= u
    below = [v for v in (Decimal(0), *d.sizes.values) if v < q]
    if below:
        assert d.cdf(max(below)) < u


@pytest.mark.invariant("I-F2")
@pytest.mark.invariant("I-F3")
@pytest.mark.invariant("I-F9")
@pytest.mark.invariant("I-F13")
@given(d=st.one_of(count_families, zero_inflated()))
def test_grid_quantiles_are_ordered_nonnegative_finite_and_whole_for_counts(
    d: BetaNegativeBinomial | GammaPoissonNB | ZeroInflatedEmpirical,
) -> None:
    grid = d.quantiles()
    assert len(grid) == len(LEVELS)
    assert all(x.is_finite() and x >= 0 for x in grid)
    assert all(lo <= hi for lo, hi in itertools.pairwise(grid))
    if not isinstance(d, ZeroInflatedEmpirical):
        assert all(x == x.to_integral_value() for x in grid)
    mean = d.mean_exact()
    assert mean >= 0
    assert math.isfinite(float(mean))


@given(d=st.one_of(count_families, zero_inflated()))
def test_every_family_round_trips_through_its_spec(
    d: BetaNegativeBinomial | GammaPoissonNB | ZeroInflatedEmpirical,
) -> None:
    rebuilt = distribution_from_spec(d.spec())
    assert rebuilt == d
    assert rebuilt.quantiles() == d.quantiles()


@pytest.mark.invariant("I-F13")
@given(
    r=st.floats(allow_nan=True, allow_infinity=True),
    a=st.floats(allow_nan=True, allow_infinity=True),
    b=st.floats(allow_nan=True, allow_infinity=True),
)
def test_any_parameters_give_a_valid_distribution_or_a_typed_refusal(
    r: float, a: float, b: float
) -> None:
    refusal: str | None = None
    try:
        d = BetaNegativeBinomial(r, a, b)
    except InvalidDistribution as exc:
        refusal = exc.code
    if refusal is not None:
        assert refusal in {"invalid_parameter", "heavy_tail", "numeric_range", "numeric_error"}
    else:
        assert all(x.is_finite() for x in d.quantiles())
