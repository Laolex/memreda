"""Decimal totality: untrusted numbers never raise, never round (I-D8, I-D17).

Every case here used to raise ``decimal.Inexact`` (an HTTP 500) or ``OverflowError``
in row validation before task 03A.
"""

from __future__ import annotations

from decimal import Context, Decimal, localcontext
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from memreda.catalog.api import BaseUnit, ConversionError, fits_quantity, parse_factor, to_base_qty
from memreda.core.decimal import (
    DECIMAL_CONTEXT,
    EXACT_PRECISION,
    decimal_str,
    exact_product,
    parse_strict_decimal,
    significant_decimal_places,
    significant_digits,
)
from memreda.ingestion.domain.fields import (
    MAX_MINOR,
    parse_datetime,
    parse_decimal,
    to_minor_units,
)
from memreda.ingestion.domain.issues import IssueCode
from memreda.ingestion.domain.profile import NumberFormat
from memreda.ingestion.domain.validation import RowOutcome, SalesCandidate
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    INVENTORY_HEADER,
    LINES_HEADER,
    daily_profile,
    inventory_profile,
    lines_profile,
)
from tests.unit.test_ingestion_validation import codes, run

LAGOS = ZoneInfo("Africa/Lagos")
MAX_QTY = "999999999999999999.999999"  # 18 integer + 6 fractional digits: numeric(24, 6)
MAX_FACTOR = "999999999999.999999"  # 12 + 6 digits
MAX_MINOR_NAIRA = "92233720368547758.07"  # 9_223_372_036_854_775_807 kobo


def daily_row(qty: str, unit: str = "", amount: str = "", sku: str = "RICE-KG") -> RowOutcome:
    _, [outcome], _ = run(daily_profile(), DAILY_HEADER, [("01/03/2026", sku, qty, unit, amount)])
    return outcome


def line_row(qty: str, price: str = "", total: str = "") -> RowOutcome:
    _, [outcome], _ = run(
        lines_profile(line_id=False),
        LINES_HEADER,
        [("R1", "1", "2026-03-01 10:00:00", "RICE-KG", qty, price, total)],
    )
    return outcome


# ---------------------------------------------------------------- structure helpers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", (0, 0)),
        ("0.000", (0, 0)),
        ("1.50", (1, 1)),
        ("1200", (4, 0)),
        ("1200.00", (4, 0)),
        ("0.05", (0, 2)),
        ("000123.4500", (3, 2)),
        ("9" * 39, (39, 0)),
        ("0." + "0" * 39 + "1", (0, 40)),
    ],
)
def test_significant_digits_ignore_trailing_zeros(text: str, expected: tuple[int, int]) -> None:
    assert significant_digits(Decimal(text)) == expected


def test_trailing_zeros_do_not_count_as_precision() -> None:
    assert significant_decimal_places(Decimal("1.500000000")) == 1
    assert fits_quantity(Decimal("1.0000000000"))
    assert not fits_quantity(Decimal("1.0000001"))


@pytest.mark.parametrize("prec", [1, 5, 28])
def test_representability_does_not_depend_on_the_ambient_context(prec: int) -> None:
    """The old checks called ``normalize()``, which rounds to the *current* precision."""
    ambient = Context(prec=prec)  # default traps include InvalidOperation, not Inexact
    with localcontext(ambient):
        assert fits_quantity(Decimal(MAX_QTY))
        assert not fits_quantity(Decimal("9" * 39))
        assert decimal_str(Decimal("123456789012345678.123456")) == "123456789012345678.123456"
        assert significant_digits(Decimal("9" * 60)) == (60, 0)
        assert to_minor_units(Decimal(MAX_MINOR_NAIRA)) == MAX_MINOR
        assert parse_factor(MAX_FACTOR) == Decimal(MAX_FACTOR)


def test_exact_product_is_exact_or_refused() -> None:
    a, b = Decimal(MAX_QTY), Decimal(MAX_FACTOR)
    assert significant_digits(a)[0] + significant_digits(b)[0] == 30  # intermediate > 38 digits
    product = exact_product(a, b)
    with localcontext(Context(prec=200)):  # independent oracle with far more digits
        assert product == a * b
    assert len(product.as_tuple().digits) > 38
    assert exact_product(Decimal("9" * 60), Decimal("9" * 60)) is None  # 120 digits
    assert EXACT_PRECISION >= 2 * 24


def test_context_traps_inexact() -> None:
    with localcontext(DECIMAL_CONTEXT), pytest.raises(ArithmeticError):
        Decimal(1) / Decimal(3)


def test_decimal_str_is_plain_and_context_free() -> None:
    assert decimal_str(Decimal("1E+3")) == "1000"
    assert decimal_str(Decimal("2.500")) == "2.5"
    assert decimal_str(Decimal("-0.0")) == "0"
    assert decimal_str(Decimal("9" * 150)) == "9" * 150  # beyond any context precision


# ---------------------------------------------------------------- conversions


def test_39_digit_quantities_are_out_of_range_not_exceptions() -> None:
    for digits in (39, 40, 100, 4_000):
        value = Decimal("9" * digits)
        assert not fits_quantity(value)
        assert (
            to_base_qty(value, None, base_unit=BaseUnit.KG, conversions={})
            is ConversionError.OUT_OF_RANGE
        )


def test_huge_fractions_are_excess_precision() -> None:
    value = Decimal("0." + "0" * 60 + "1")
    assert to_base_qty(value, None, base_unit=BaseUnit.KG, conversions={}) is (
        ConversionError.EXCESS_PRECISION
    )


def test_intermediate_product_beyond_38_digits_gives_an_explicit_outcome() -> None:
    """17 + 6 digits times 12 + 6 digits is a 41-digit exact product (was Inexact).

    Precision is checked before range, so this one is reported as ``excess_precision``
    (12 fractional digits); a whole-number pair of the same magnitude is out of range.
    """
    conversions = {"pack": Decimal(MAX_FACTOR), "whole": Decimal("999999999999")}
    assert (
        to_base_qty(
            Decimal("99999999999999999.999999"),
            "pack",
            base_unit=BaseUnit.KG,
            conversions=conversions,
        )
        is ConversionError.EXCESS_PRECISION
    )
    assert (
        to_base_qty(
            Decimal("99999999999999999"), "whole", base_unit=BaseUnit.KG, conversions=conversions
        )
        is ConversionError.OUT_OF_RANGE
    )


def test_maximum_valid_combinations() -> None:
    conversions = {"pack": Decimal(MAX_FACTOR), "unit": Decimal(1), "milli": Decimal("0.000001")}
    # Largest accepted quantity at factor 1.
    assert to_base_qty(
        Decimal(MAX_QTY), "unit", base_unit=BaseUnit.KG, conversions=conversions
    ) == (Decimal(MAX_QTY))
    # Largest factor with the largest quantity that keeps the product storable.
    assert to_base_qty(Decimal(1), "pack", base_unit=BaseUnit.KG, conversions=conversions) == (
        Decimal(MAX_FACTOR)
    )
    # 1_000_000 * 999999999999.999999 = 999999999999999999 exactly: the largest product.
    assert to_base_qty(
        Decimal(1_000_000), "pack", base_unit=BaseUnit.KG, conversions=conversions
    ) == Decimal("9" * 18)
    # One more unit of quantity pushes it to 19 integer digits.
    assert (
        to_base_qty(Decimal(1_000_001), "pack", base_unit=BaseUnit.KG, conversions=conversions)
        is ConversionError.OUT_OF_RANGE
    )
    # The smallest representable quantity survives a conversion.
    assert to_base_qty(
        Decimal("0.000001"), "unit", base_unit=BaseUnit.KG, conversions=conversions
    ) == (Decimal("0.000001"))
    # One more digit of precision after the multiplication is refused, not rounded.
    assert to_base_qty(Decimal("0.5"), "milli", base_unit=BaseUnit.KG, conversions=conversions) is (
        ConversionError.EXCESS_PRECISION
    )


def test_boundary_of_the_integer_digit_limit_is_exact() -> None:
    kg: dict[str, Decimal] = {}
    assert to_base_qty(Decimal("9" * 18), None, base_unit=BaseUnit.KG, conversions=kg) == Decimal(
        "9" * 18
    )
    assert to_base_qty(Decimal("1" + "0" * 18), None, base_unit=BaseUnit.KG, conversions=kg) is (
        ConversionError.OUT_OF_RANGE
    )
    assert to_base_qty(
        Decimal("1" + "0" * 17), "x", base_unit=BaseUnit.KG, conversions={"x": Decimal(10)}
    ) is (ConversionError.OUT_OF_RANGE)


# ---------------------------------------------------------------- money


def test_money_at_the_bigint_boundary() -> None:
    assert to_minor_units(Decimal(MAX_MINOR_NAIRA)) == MAX_MINOR
    assert to_minor_units(Decimal("92233720368547758.08")) is IssueCode.QUANTITY_OUT_OF_RANGE
    assert to_minor_units(Decimal("0.01")) == 1
    assert to_minor_units(Decimal("0.005")) is IssueCode.EXCESS_PRECISION
    assert to_minor_units(Decimal("9" * 38 + ".99")) is IssueCode.QUANTITY_OUT_OF_RANGE
    assert to_minor_units(Decimal("9" * 4_000)) is IssueCode.QUANTITY_OUT_OF_RANGE
    assert to_minor_units(Decimal(0)) == 0


# ---------------------------------------------------------------- the row pipeline


@pytest.mark.parametrize("digits", [39, 40, 60, 2_000])
def test_oversized_integer_quantities_are_rejected_with_a_code(digits: int) -> None:
    outcome = daily_row("9" * digits)
    assert not outcome.accepted
    assert codes(outcome) == {"quantity_out_of_range"}


def test_oversized_revenue_and_price_are_rejected_with_a_code() -> None:
    for text in ("9" * 39, "9" * 38 + ".99", "92233720368547758.08"):
        assert "quantity_out_of_range" in codes(daily_row("1", amount=text)), text
        assert "quantity_out_of_range" in codes(line_row("1", price=text)), text
    assert "excess_precision" in codes(daily_row("1", amount="1.005"))


def test_revenue_at_the_permitted_limit_is_accepted() -> None:
    outcome = daily_row("1", amount=MAX_MINOR_NAIRA)
    assert outcome.accepted
    assert isinstance(outcome.candidate, SalesCandidate)
    assert outcome.candidate.revenue_minor == MAX_MINOR


def test_price_times_quantity_at_the_limits_is_exact_and_flagged() -> None:
    """A 19-digit price times a 24-digit quantity needs 43 digits (was Inexact -> 500)."""
    outcome = line_row(MAX_QTY, price=MAX_MINOR_NAIRA, total=MAX_MINOR_NAIRA)
    assert outcome.accepted
    [mismatch] = [i for i in outcome.issues if i.code is IssueCode.REVENUE_PRICE_MISMATCH]
    with localcontext(Context(prec=200)):  # independent oracle
        expected = Decimal(MAX_MINOR) * Decimal(MAX_QTY)
    assert mismatch.details["expected_minor"] == decimal_str(expected)


def test_price_times_quantity_matching_exactly_is_not_flagged() -> None:
    outcome = line_row("3", price="1.50", total="4.50")
    assert outcome.accepted
    assert IssueCode.REVENUE_PRICE_MISMATCH not in {i.code for i in outcome.issues}


def test_maximum_quantity_row_is_accepted_for_a_continuous_unit() -> None:
    outcome = daily_row(MAX_QTY)
    assert outcome.accepted
    assert isinstance(outcome.candidate, SalesCandidate)
    assert outcome.candidate.quantity_base_qty == Decimal(MAX_QTY)


def test_trailing_zeros_beyond_six_places_are_not_excess_precision() -> None:
    outcome = daily_row("1.5000000000")
    assert outcome.accepted
    assert "excess_precision" in codes(daily_row("1.0000001"))


def test_conversion_overflow_through_the_pipeline() -> None:
    outcome = daily_row("99999999999999999.999999", unit="g")  # RICE: g = 0.001 kg
    assert not outcome.accepted
    assert codes(outcome) == {"excess_precision"}  # 17.6 digits * 0.001 needs 9 decimals


# ---------------------------------------------------------------- dates at the edges


@pytest.mark.parametrize("value", ["0001-01-01 00:00:00", "0001-01-01 00:00:00+0100"])
def test_edge_datetimes_are_invalid_not_exceptions(value: str) -> None:
    fmt = "%Y-%m-%d %H:%M:%S%z" if "+" in value else "%Y-%m-%d %H:%M:%S"
    assert parse_datetime(value, fmt, LAGOS) is IssueCode.INVALID_DATETIME


def test_edge_timestamps_through_the_pipeline() -> None:
    spec: dict[str, Any] = lines_profile(line_id=False, datetime_format="%Y-%m-%d %H:%M:%S%z")
    for stamp in ("9999-12-31 23:30:00+0000", "0001-01-01 00:00:00+0100"):
        _, [outcome], _ = run(
            spec,
            LINES_HEADER,
            [("R1", "1", stamp, "RICE-KG", "1", "", "")],
        )
        assert not outcome.accepted
        assert "invalid_datetime" in codes(outcome), stamp


def test_edge_inventory_snapshot_dates() -> None:
    _, [early, late], _ = run(
        inventory_profile(snapshot_time_of_day="00:00:00"),
        INVENTORY_HEADER,
        [("0001-01-01", "RICE-KG", "1"), ("9999-12-31", "RICE-KG", "1")],
    )
    assert "invalid_datetime" in codes(early)
    assert not late.accepted  # 9999 is simply in the future


def test_number_parsing_is_total_for_pathological_text() -> None:
    fmt = NumberFormat(thousands_separator=",", strip_tokens=("₦",))
    for text in ("", "+", "-", ",", ".", "₦", "₦₦", "1,", ",1", "1,,000", "٣", "１２", "1_000"):
        parse_decimal(text, fmt)  # must not raise
    with pytest.raises(ValueError, match="plain decimal"):
        parse_strict_decimal("١٢٣")
