"""Property tests for task 03A: decimal totality, unambiguous identity and hashing.

The oracles here are independent of ``core.decimal``: they work on the digit strings
and on Python integers, not on ``Decimal`` contexts.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.catalog.api import BaseUnit, ConversionError, fits_quantity, to_base_qty
from memreda.core.decimal import decimal_str
from memreda.ingestion.domain.fields import MAX_MINOR, to_minor_units
from memreda.ingestion.domain.issues import IssueCode, Severity
from memreda.ingestion.domain.validation import (
    SalesCandidate,
    encode_line_id,
)
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    LINES_HEADER,
    daily_profile,
    lines_profile,
)
from tests.unit.test_ingestion_validation import codes, run

# ---------------------------------------------------------------- decimal boundaries

digit_strings = st.text(alphabet="0123456789", min_size=1, max_size=45)
boundary_numbers = st.builds(
    lambda integer, fraction, trailing: (
        integer + ("." + fraction + "0" * trailing if fraction or trailing else "")
    ),
    integer=st.one_of(
        digit_strings,
        st.integers(14, 22).map(lambda n: "9" * n),
        st.integers(14, 22).map(lambda n: "1" + "0" * (n - 1)),
    ),
    fraction=st.text(alphabet="0123456789", max_size=9),
    trailing=st.integers(0, 4),
)


def oracle_fits(text: str) -> tuple[bool, str]:
    """(fits numeric(24, 6), reason) from the digit strings alone."""
    integer, _, fraction = text.partition(".")
    integer = integer.lstrip("0")
    fraction = fraction.rstrip("0")
    if len(fraction) > 6:
        return False, "excess_precision"
    if len(integer) > 18:
        return False, "quantity_out_of_range"
    return True, ""


@pytest.mark.invariant("I-D17")
@given(text=boundary_numbers)
def test_quantity_representability_matches_an_independent_oracle(text: str) -> None:
    fits, reason = oracle_fits(text)
    assert fits_quantity(Decimal(text)) == fits
    result = to_base_qty(Decimal(text), None, base_unit=BaseUnit.KG, conversions={})
    if fits:
        assert result == Decimal(text)  # factor 1: exact, unchanged
    else:
        assert result == ConversionError(reason)


@pytest.mark.invariant("I-D17")
@given(text=boundary_numbers)
def test_a_quantity_cell_never_raises_and_gets_the_oracle_outcome(text: str) -> None:
    _, [outcome], _ = run(daily_profile(), DAILY_HEADER, [("01/03/2026", "RICE-KG", text, "", "")])
    fits, reason = oracle_fits(text)
    assert outcome.accepted == fits
    if not fits:
        assert reason in codes(outcome)


def scaled_decimal(units: int, places: int) -> Decimal:
    """``units / 10**places`` built with the exact string constructor (no context)."""
    return Decimal(f"{units}E-{places}")


# Quantities and factors as integers scaled by 10^6, mixing small values with values
# at the top of their ranges (numeric(24, 6) and a 12 + 6 digit factor).
quantity_units = st.one_of(
    st.integers(0, 10**24 - 1), st.integers(0, 10**9), st.integers(10**24 - 5, 10**24 - 1)
)
factor_units = st.one_of(
    st.integers(1, 10**18 - 1), st.integers(1, 10**8), st.integers(10**18 - 5, 10**18 - 1)
)


@pytest.mark.invariant("I-D8")
@pytest.mark.invariant("I-D17")
@given(q=quantity_units, f=factor_units)
def test_conversion_outcome_matches_exact_integer_arithmetic(q: int, f: int) -> None:
    """The exact product of the scaled integers (scale 10^12) is the oracle."""
    result = to_base_qty(
        scaled_decimal(q, 6), "p", base_unit=BaseUnit.KG, conversions={"p": scaled_decimal(f, 6)}
    )
    scaled, remainder = divmod(q * f, 10**6)  # product scaled by 10^6, when representable
    if remainder == 0 and scaled < 10**24:
        assert result == scaled_decimal(scaled, 6)
    elif remainder:
        assert result is ConversionError.EXCESS_PRECISION
    else:
        assert result is ConversionError.OUT_OF_RANGE


money_units = st.one_of(
    st.integers(0, 10**19),
    st.integers(MAX_MINOR - 3, MAX_MINOR + 3),
    st.integers(0, 10**60),
)


@pytest.mark.invariant("I-D17")
@given(units=money_units, places=st.integers(0, 6))
def test_minor_unit_conversion_is_total_and_exact(units: int, places: int) -> None:
    """amount = units / 10^places naira; kobo = units * 100 / 10^places (integer oracle)."""
    result = to_minor_units(scaled_decimal(units, places))
    kobo, remainder = divmod(units * 100, 10**places)
    if remainder:
        assert result is IssueCode.EXCESS_PRECISION
    elif kobo > MAX_MINOR:
        assert result is IssueCode.QUANTITY_OUT_OF_RANGE
    else:
        assert result == kobo


# ---------------------------------------------------------------- totality of the pipeline

numeric_junk = st.text(alphabet="0123456789.,-+eE₦ NGNa=\t\x1f", max_size=70)
long_digits = st.integers(1, 3_000).map(lambda n: "9" * n)
cell = st.one_of(numeric_junk, long_digits, st.just(""), boundary_numbers)
date_cell = st.one_of(
    st.just("01/03/2026"),
    st.text(alphabet="0123456789/-: ", max_size=20),
    st.sampled_from(["31/12/9999", "01/01/0001", "29/02/2025", "00/00/0000", "1/1/1"]),
)


@pytest.mark.invariant("I-D17")
@given(
    rows=st.lists(
        st.tuples(
            date_cell,
            st.sampled_from(["RICE-KG", "MILK-400G", "NOPE", "SOAP"]),
            cell,
            st.sampled_from(["", "g", "carton", "x"]),
            cell,
        ),
        min_size=1,
        max_size=12,
    )
)
def test_validation_never_raises_for_arbitrary_cells(rows: list[tuple[str, ...]]) -> None:
    result, outcomes, _ = run(daily_profile(), DAILY_HEADER, rows)
    assert len(outcomes) == len(rows) == result.profile.rows_total
    for outcome in outcomes:
        errors = [i for i in outcome.issues if i.severity is Severity.ERROR]
        assert outcome.accepted == (not errors)
        if outcome.accepted:
            assert isinstance(outcome.candidate, SalesCandidate)
            assert fits_quantity(outcome.candidate.quantity_base_qty)


stamp = st.one_of(
    st.just("2026-03-01 10:00:00"),
    st.sampled_from(
        ["0001-01-01 00:00:00", "9999-12-31 23:59:59", "2026-03-08 02:30:00", "bad", ""]
    ),
    st.text(alphabet="0123456789-: ", max_size=22),
)


@pytest.mark.invariant("I-D17")
@given(rows=st.lists(st.tuples(stamp, cell, cell, cell), min_size=1, max_size=8))
def test_line_validation_never_raises_for_arbitrary_timestamps_and_money(
    rows: list[tuple[str, ...]],
) -> None:
    data = [
        (f"R{i}", "1", ts, "RICE-KG", qty, price, total)
        for i, (ts, qty, price, total) in enumerate(rows)
    ]
    _, outcomes, _ = run(lines_profile(), LINES_HEADER, data)
    assert len(outcomes) == len(rows)
    for outcome in outcomes:
        assert outcome.accepted == (not any(i.severity is Severity.ERROR for i in outcome.issues))


# ---------------------------------------------------------------- identity encoding

# Characters that delimit or escape: the old separator (U+001F), pipes, quotes, brackets,
# commas, backslash, line breaks, tab and a few ordinary letters.
nasty_text = st.text(alphabet="ab1|,;\"'[]\\\x1f\x1e\x01\n\r\t \u2028é", min_size=1, max_size=8)
part = nasty_text.filter(lambda t: t == t.strip() and t != "")
line_ids = st.lists(part, min_size=1, max_size=3)


@pytest.mark.invariant("I-D16")
@given(a=line_ids, b=line_ids)
def test_line_id_encoding_is_injective(a: list[str], b: list[str]) -> None:
    assert (encode_line_id(a) == encode_line_id(b)) == (a == b)


@pytest.mark.invariant("I-D16")
@given(a=st.tuples(part, part), b=st.tuples(part, part))
def test_receipt_lines_collide_only_when_their_parts_are_equal(
    a: tuple[str, str], b: tuple[str, str]
) -> None:
    rows = [
        (a[0], a[1], "2026-03-01 10:00:00", "RICE-KG", "1", "", ""),
        (b[0], b[1], "2026-03-01 11:00:00", "RICE-KG", "1", "", ""),
    ]
    _, outcomes, _ = run(lines_profile(), LINES_HEADER, rows)
    duplicates = ["duplicate_identity_in_file" in codes(o) for o in outcomes]
    assert duplicates == [a == b, a == b]
    assert [o.accepted for o in outcomes] == [a != b, a != b]


nasty_or_none = st.one_of(st.none(), nasty_text)
decimals = st.builds(
    lambda i, f: Decimal(f"{i}.{f}"), st.integers(0, 10**6), st.integers(0, 999).map(str)
)
candidates = st.builds(
    SalesCandidate,
    line_number=st.integers(1, 5),
    product_id=st.sampled_from([UUID(int=1), UUID(int=2)]),
    business_date=st.sampled_from([date(2026, 3, 1), date(2026, 3, 2)]),
    granularity=st.sampled_from(["daily", "line"]),
    sold_at=st.one_of(st.none(), st.just(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))),
    line_id=nasty_or_none,
    source_quantity=decimals,
    source_unit=nasty_or_none,
    quantity_base_qty=decimals,
    revenue_minor=st.one_of(st.none(), st.integers(0, 3)),
    unit_price_minor=st.one_of(st.none(), st.integers(0, 3)),
    currency=st.just("NGN"),
)


@pytest.mark.invariant("I-D16")
@given(a=candidates, b=candidates)
def test_candidate_canonical_form_is_injective(a: SalesCandidate, b: SalesCandidate) -> None:
    assert (a.canonical() == b.canonical()) == (a == b)


@pytest.mark.invariant("I-D16")
def test_canonical_form_survives_embedded_separators_and_newlines() -> None:
    base: dict[str, Any] = {
        "line_number": 3,
        "product_id": UUID(int=1),
        "business_date": date(2026, 3, 1),
        "granularity": "line",
        "sold_at": datetime(2026, 3, 1, 9, 0, tzinfo=UTC),
        "source_quantity": Decimal(1),
        "quantity_base_qty": Decimal(1),
        "revenue_minor": None,
        "unit_price_minor": None,
        "currency": "NGN",
    }
    a = SalesCandidate(line_id="a|b", source_unit="c", **base)
    b = SalesCandidate(line_id="a", source_unit="b|c", **base)
    c = SalesCandidate(line_id="x\ny", source_unit=None, **base)
    assert len({a.canonical(), b.canonical(), c.canonical()}) == 3
    assert "\n" not in c.canonical()  # one record per line in the hashed stream
    assert decimal_str(Decimal("1.50")) == "1.5"
