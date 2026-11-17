"""Property tests on generated data for the ingestion invariants."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.catalog.api import BaseUnit, from_base_qty, normalize_text, to_base_qty
from memreda.core.decimal import decimal_places
from memreda.ingestion.domain.csv_reader import Limits, RawRecord, read_csv
from memreda.ingestion.domain.daily_sales import (
    DailySalesStatus,
    SalesAggregate,
    fold_daily_sales,
    total,
)
from memreda.ingestion.domain.fields import parse_decimal
from memreda.ingestion.domain.profile import FileFormat, NumberFormat
from memreda.ingestion.domain.validation import RowOutcome, SalesCandidate
from tests.fixtures.synthetic.builders import DAILY_HEADER, daily_profile
from tests.unit.test_ingestion_parsing import opener
from tests.unit.test_ingestion_validation import run


@given(st.text(max_size=40))
def test_alias_normalization_is_idempotent(value: str) -> None:
    once = normalize_text(value)
    assert normalize_text(once) == once


@given(st.text(max_size=20), st.text(max_size=20))
def test_alias_collision_is_symmetric_with_normalization(a: str, b: str) -> None:
    assert (normalize_text(a) == normalize_text(b)) == (
        normalize_text(normalize_text(a)) == normalize_text(normalize_text(b))
    )


quantities = st.decimals(min_value=0, max_value=10**9, places=3, allow_nan=False)
factors = st.decimals(min_value=Decimal("0.001"), max_value=1000, places=3, allow_nan=False)


@pytest.mark.invariant("I-D8")
@given(qty=quantities, factor=factors)
def test_conversion_is_exact_or_refused_never_rounded(qty: Decimal, factor: Decimal) -> None:
    result = to_base_qty(qty, "pack", base_unit=BaseUnit.KG, conversions={"pack": factor})
    if isinstance(result, Decimal):
        assert result == qty * factor  # exact product
        assert from_base_qty(result, factor) == qty  # inverse returns the original
    else:
        assert decimal_places((qty * factor).normalize()) > 6 or qty * factor >= 10**18


@pytest.mark.invariant("I-D9")
@given(qty=st.decimals(max_value=-Decimal("0.000001"), min_value=-(10**6), places=6))
def test_negative_quantities_never_become_observations(qty: Decimal) -> None:
    _, [o], _ = run(daily_profile(), DAILY_HEADER, [("01/03/2026", "RICE-KG", f"{qty:f}", "", "")])
    assert not o.accepted
    assert "negative_quantity" in {i.code.value for i in o.issues}


separators = st.sampled_from(
    [
        NumberFormat(),
        NumberFormat(thousands_separator=","),
        NumberFormat(decimal_separator=",", thousands_separator="."),
        NumberFormat(decimal_separator=",", thousands_separator=" "),
    ]
)


@given(
    value=st.decimals(min_value=-(10**12), max_value=10**12, places=4, allow_nan=False),
    fmt=separators,
)
def test_formatted_numbers_round_trip_exactly(value: Decimal, fmt: NumberFormat) -> None:
    integer, _, fraction = f"{abs(value):f}".partition(".")
    if fmt.thousands_separator:
        integer = f"{int(integer):,}".replace(",", fmt.thousands_separator)
    text = (
        ("-" if value < 0 else "")
        + integer
        + (fmt.decimal_separator + fraction if fraction else "")
    )
    assert parse_decimal(text, fmt) == value


cell_text = st.text(
    alphabet=st.characters(blacklist_categories=["Cs"], blacklist_characters="\x00"), max_size=15
)


@pytest.mark.invariant("I-D2")
@given(
    rows=st.lists(st.lists(cell_text, min_size=2, max_size=2), min_size=1, max_size=8),
    delimiter=st.sampled_from([",", ";", "\t", "|"]),
)
def test_csv_cells_round_trip_exactly(rows: list[list[str]], delimiter: str) -> None:
    rows = [r for r in rows if any(c != "" for c in r)] or [["x", "y"]]
    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    writer.writerow(["a", "b"])
    writer.writerows(rows)
    items = list(
        read_csv(
            opener(out.getvalue().encode("utf-8")),
            FileFormat(encoding="utf-8", delimiter=delimiter),
            Limits(),
        )
    )
    records = [i.cells for i in items if isinstance(i, RawRecord)]
    assert records == [tuple(r) for r in rows]


skus = st.sampled_from(["MILK-400G", "RICE-KG", "UNKNOWN", "M400", "SOAP"])
days = st.integers(min_value=1, max_value=4).map(lambda d: f"0{d}/03/2026")
qty_text = st.sampled_from(["0", "1", "2", "2.5", "-1", "x", "1e2", ""])
rows_strategy = st.lists(st.tuples(days, skus, qty_text, st.just(""), st.just("")), max_size=25)


@pytest.mark.invariant("I-D4")
@given(rows=rows_strategy)
def test_every_row_is_accepted_or_rejected_and_nothing_is_fabricated(
    rows: list[tuple[str, ...]],
) -> None:
    if not rows:
        return
    result, outcomes, _ = run(daily_profile(), DAILY_HEADER, rows)
    p = result.profile
    assert p.rows_accepted + p.rows_rejected == p.rows_total == len(rows) == len(outcomes)
    accepted = [o for o in outcomes if o.accepted]
    assert len(accepted) == p.rows_accepted
    # Each candidate comes from its own source row, and keys are unique among accepted rows.
    keys = [
        (o.candidate.product_id, o.candidate.business_date)
        for o in accepted
        if isinstance(o.candidate, SalesCandidate)
    ]
    assert len(keys) == len(set(keys))
    assert {o.record.line_number for o in accepted} <= {o.record.line_number for o in outcomes}


@given(rows=rows_strategy)
def test_validation_is_deterministic(rows: list[tuple[str, ...]]) -> None:
    if not rows:
        return
    first, a, _ = run(daily_profile(), DAILY_HEADER, rows)
    second, b, _ = run(daily_profile(), DAILY_HEADER, rows)
    assert first.result_sha256 == second.result_sha256
    assert [o.issues for o in a] == [o.issues for o in b]


def _outcome_summary(o: RowOutcome) -> Any:
    return (o.record.line_number, o.accepted)


START = date(2026, 1, 1)
aggregates = st.lists(
    st.tuples(
        st.integers(0, 9),
        st.integers(0, 4),
        st.decimals(min_value=0, max_value=1000, places=2, allow_nan=False),
    ),
    max_size=15,
    unique_by=lambda t: (t[0], t[1]),
)
coverage = st.lists(st.tuples(st.integers(0, 9), st.integers(0, 3)), max_size=3)


@pytest.mark.invariant("I-D5")
@given(aggs=aggregates, cov=coverage)
def test_fold_never_turns_absence_into_zero_without_coverage(
    aggs: list[tuple[int, int, Decimal]], cov: list[tuple[int, int]]
) -> None:
    products = [UUID(int=i + 1) for i in range(5)]
    sales = [
        SalesAggregate(products[p], START + timedelta(days=d), q, 1, True, (uuid4(),))
        for d, p, q in aggs
    ]
    ranges = [(START + timedelta(days=s), START + timedelta(days=s + n)) for s, n in cov]
    entries = fold_daily_sales(
        product_ids=products,
        start=START,
        end=START + timedelta(days=9),
        aggregates=sales,
        coverage=ranges,
        inventory=[],
    )
    assert len(entries) == 5 * 10
    assert len({(e.product_id, e.business_date) for e in entries}) == len(entries)
    observed = {(a.product_id, a.business_date) for a in sales}
    for e in entries:
        covered = any(s <= e.business_date <= t for s, t in ranges)
        key = (e.product_id, e.business_date)
        if key in observed:
            assert e.status is DailySalesStatus.OBSERVED
        elif covered:
            assert (e.status, e.quantity_base_qty) == (DailySalesStatus.OBSERVED_ZERO, Decimal(0))
        else:
            assert (e.status, e.quantity_base_qty) == (DailySalesStatus.MISSING, None)


@pytest.mark.invariant("I-D10")
@given(aggs=aggregates)
def test_fold_conserves_totals_exactly(aggs: list[tuple[int, int, Decimal]]) -> None:
    products = [UUID(int=i + 1) for i in range(5)]
    sales = [
        SalesAggregate(products[p], START + timedelta(days=d), q, 2, False, ()) for d, p, q in aggs
    ]
    entries = fold_daily_sales(
        product_ids=products,
        start=START,
        end=START + timedelta(days=9),
        aggregates=sales,
        coverage=[],
        inventory=[],
    )
    assert total(entries) == sum((a.quantity_base_qty for a in sales), Decimal(0))
