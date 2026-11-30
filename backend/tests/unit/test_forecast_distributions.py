"""Empirical distributions and quantile helpers (I-F2, I-F3, I-F9). Synthetic values only."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.forecasting.domain.config import QUANTILE_GRID_ID
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.families import distribution_from_spec
from memreda.forecasting.domain.quantiles import (
    CENTRAL_INTERVALS,
    LEVEL_LABELS,
    LEVELS,
    InvalidDistribution,
    check_quantiles,
    fraction_to_decimal6,
    tail_supported,
    unsupported_levels,
)

D = Decimal


def emp(values: list[str], counts: list[int]) -> Empirical:
    return Empirical(tuple(D(v) for v in values), tuple(counts))


def test_the_grid_is_the_documented_nine_levels() -> None:
    assert QUANTILE_GRID_ID == "q9-v1"
    assert [float(p) for p in LEVELS] == [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99]
    assert [Fraction(label) for label in LEVEL_LABELS] == list(LEVELS)
    # central intervals are symmetric around the median
    for lower, upper in CENTRAL_INTERVALS.values():
        assert LEVELS[lower] + LEVELS[upper] == 1


# ---------------------------------------------------------------- hand-computed cases
def test_quantiles_of_a_small_distribution_by_hand() -> None:
    # P(0)=1/4, P(2)=2/4, P(5)=1/4. cumulative: 0.25, 0.75, 1.0
    d = emp(["0", "2", "5"], [1, 2, 1])
    assert d.quantile(Fraction(1, 100)) == 0
    assert d.quantile(Fraction(1, 4)) == 0  # F(0) = 0.25 >= 0.25 exactly: the boundary is inclusive
    assert d.quantile(Fraction(26, 100)) == 2
    assert d.quantile(Fraction(1, 2)) == 2
    assert d.quantile(Fraction(3, 4)) == 2  # F(2) = 0.75 >= 0.75 exactly
    assert d.quantile(Fraction(76, 100)) == 5
    assert d.quantile(Fraction(99, 100)) == 5
    assert d.quantile(Fraction(1)) == 5


def test_mean_variance_and_cdf_by_hand() -> None:
    d = emp(["0", "2", "5"], [1, 2, 1])
    assert d.mean_exact() == Fraction(9, 4)  # (0 + 4 + 5) / 4
    assert d.variance_exact() == Fraction(51, 16)  # 33/4 - (9/4)^2
    assert d.cdf(D("-1")) == 0
    assert d.cdf(D("1")) == Fraction(1, 4)
    assert d.cdf(D("2")) == Fraction(3, 4)
    assert d.cdf(D("100")) == 1
    assert d.mean() == D("2.250000")


def test_a_uniform_five_point_sample_has_the_expected_grid() -> None:
    d = Empirical.from_samples([D(v) for v in [1, 2, 3, 4, 5] * 4])
    assert d.quantiles() == tuple(D(v) for v in (1, 1, 1, 2, 3, 4, 5, 5, 5))
    assert d.mean_exact() == 3


def test_from_samples_merges_equal_values_and_sorts() -> None:
    d = Empirical.from_samples([D("3"), D("1"), D("3"), D("1.0"), D("2")])
    assert d.values == (D("1"), D("2"), D("3"))
    assert d.counts == (2, 1, 2)


def test_quantile_level_must_be_inside_zero_one() -> None:
    d = emp(["1"], [1])
    for bad in (Fraction(0), Fraction(-1, 2), Fraction(3, 2)):
        with pytest.raises(ValueError, match="level must be"):
            d.quantile(bad)


@pytest.mark.parametrize(
    ("values", "counts", "code"),
    [
        ([], [], "empty_or_mismatched_empirical"),
        (["1", "2"], [1], "empty_or_mismatched_empirical"),
        (["1"], [0], "nonpositive_count"),
        (["-1"], [1], "invalid_support"),
        (["NaN"], [1], "invalid_support"),
        (["Infinity"], [1], "invalid_support"),
        (["2", "1"], [1, 1], "support_not_increasing"),
        (["1", "1"], [1, 1], "support_not_increasing"),
    ],
)
def test_malformed_distributions_are_rejected(
    values: list[str], counts: list[int], code: str
) -> None:
    with pytest.raises(InvalidDistribution) as caught:
        emp(values, counts)
    assert caught.value.code == code


# ---------------------------------------------------------------- the CDF definition
supports = st.lists(st.integers(0, 500), min_size=1, max_size=40, unique=True).map(sorted)


@given(values=supports, data=st.data())
def test_quantile_is_the_smallest_value_whose_cdf_reaches_the_level(
    values: list[int], data: st.DataObject
) -> None:
    counts = [data.draw(st.integers(1, 30)) for _ in values]
    d = Empirical(tuple(D(v) for v in values), tuple(counts))
    for level in LEVELS:
        q = d.quantile(level)
        assert d.cdf(q) >= level  # F(Q(u)) >= u
        below = [v for v in d.values if v < q]
        assert all(d.cdf(v) < level for v in below)  # nothing smaller reaches u
        assert q in d.values  # type 1: an observed value, never interpolated


@given(values=supports, data=st.data())
def test_quantiles_are_nondecreasing_in_the_level(values: list[int], data: st.DataObject) -> None:
    counts = [data.draw(st.integers(1, 30)) for _ in values]
    d = Empirical(tuple(D(v) for v in values), tuple(counts))
    qs = d.quantiles()
    assert list(qs) == sorted(qs)
    check_quantiles(qs, is_discrete=True)
    assert min(d.values) <= d.mean_exact() <= max(d.values)


@given(values=supports, data=st.data())
def test_spec_round_trip_reproduces_every_quantile_and_the_mean(
    values: list[int], data: st.DataObject
) -> None:
    counts = [data.draw(st.integers(1, 30)) for _ in values]
    d = Empirical(tuple(D(v) for v in values), tuple(counts))
    rebuilt = distribution_from_spec(d.spec())
    assert rebuilt == d
    assert rebuilt.quantiles() == d.quantiles()
    assert rebuilt.mean_exact() == d.mean_exact()


def test_spec_is_json_safe_and_exact_for_decimals() -> None:
    import json

    d = emp(["0.000001", "2.5", "123456789012345678.123456"], [1, 2, 3])
    text = json.dumps(d.spec(), allow_nan=False)
    assert distribution_from_spec(json.loads(text)) == d


def test_a_spec_of_an_unknown_or_broken_family_is_rejected() -> None:
    with pytest.raises(InvalidDistribution) as unknown:
        distribution_from_spec({"family": "gamma"})
    assert unknown.value.code == "unknown_family"
    with pytest.raises(InvalidDistribution) as broken:
        distribution_from_spec({"family": "empirical", "values": ["x"], "counts": [1]})
    assert broken.value.code == "malformed_spec"


# ---------------------------------------------------------------- quantization
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Fraction(1, 2), "0.500000"),
        (Fraction(5, 10**7), "0.000000"),  # tie: half-even rounds to the even digit 0
        (Fraction(15, 10**7), "0.000002"),  # tie: half-even rounds 1 up to the even digit 2
        (Fraction(25, 10**7), "0.000002"),  # tie: stays at the even digit 2
        (Fraction(1, 3), "0.333333"),
        (Fraction(2, 3), "0.666667"),
        (Fraction(0), "0.000000"),
    ],
)
def test_fractions_quantize_half_even_to_six_places(value: Fraction, expected: str) -> None:
    assert str(fraction_to_decimal6(value)) == expected


def test_quantization_is_exact_for_numbers_beyond_default_decimal_precision() -> None:
    big = Fraction(10**22 + 1, 1)
    assert fraction_to_decimal6(big) == D(10**22 + 1)


@given(a=st.fractions(min_value=0, max_value=10**6), b=st.fractions(min_value=0, max_value=10**6))
def test_quantization_preserves_order(a: Fraction, b: Fraction) -> None:
    low, high = sorted((a, b))
    assert fraction_to_decimal6(low) <= fraction_to_decimal6(high)


# ---------------------------------------------------------------- level support and checks
def test_a_tail_level_needs_enough_effective_observations() -> None:
    assert not tail_supported(Fraction(1, 100), 99)
    assert tail_supported(Fraction(1, 100), 100)
    assert tail_supported(Fraction(99, 100), 100)  # symmetric
    assert not tail_supported(Fraction(99, 100), 99)
    assert unsupported_levels(20) == ("0.01", "0.99")
    assert unsupported_levels(100) == ()
    assert unsupported_levels(10) == ("0.01", "0.05", "0.95", "0.99")


@pytest.mark.parametrize(
    ("quantiles", "discrete", "code"),
    [
        ((D(0),) * 8, True, "wrong_quantile_count"),
        ((D(2), D(1)) + (D(3),) * 7, True, "quantiles_not_ordered"),
        ((D(-1),) + (D(1),) * 8, True, "negative_quantile"),
        ((D("1.5"),) * 9, True, "non_integer_quantile"),
        ((D("NaN"),) * 9, False, "non_finite_quantile"),
    ],
)
@pytest.mark.invariant("I-F5")
def test_invalid_quantile_sets_are_rejected(
    quantiles: tuple[Decimal, ...], discrete: bool, code: str
) -> None:
    with pytest.raises(InvalidDistribution) as caught:
        check_quantiles(quantiles, is_discrete=discrete)
    assert caught.value.code == code


def test_a_fraction_is_a_valid_quantile_for_a_continuous_unit() -> None:
    check_quantiles(tuple(D("1.5") for _ in range(9)), is_discrete=False)
