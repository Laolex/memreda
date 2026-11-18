"""Row validation, conflict classification, coverage rules and the daily fold."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from memreda.catalog.api import AliasKind, BaseUnit, CatalogSnapshot, SnapshotProduct
from memreda.ingestion.domain.coverage import (
    CoverageClaim,
    CoverageRejected,
    check_coverage_claim,
)
from memreda.ingestion.domain.csv_reader import Limits
from memreda.ingestion.domain.daily_sales import (
    CensoringFlag,
    DailySalesStatus,
    InventoryEvidence,
    SalesAggregate,
    fold_daily_sales,
)
from memreda.ingestion.domain.issues import FileLevelError, Issue, IssueCode
from memreda.ingestion.domain.profile import DatasetKind, MappingProfileSpec
from memreda.ingestion.domain.validation import (
    ActiveIndex,
    EvaluationResult,
    InventoryCandidate,
    RowOutcome,
    SalesCandidate,
    encode_line_id,
    evaluate,
)
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    INVENTORY_HEADER,
    LINES_HEADER,
    csv_bytes,
    daily_profile,
    inventory_profile,
    lines_profile,
)
from tests.unit.test_ingestion_parsing import opener

NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
LAGOS = ZoneInfo("Africa/Lagos")
MILK, RICE, SOAP = uuid4(), uuid4(), uuid4()
CATALOG = CatalogSnapshot(
    products={
        MILK: SnapshotProduct(MILK, "MILK-400G", BaseUnit.EACH, {"carton": Decimal(24)}),
        RICE: SnapshotProduct(
            RICE, "RICE-KG", BaseUnit.KG, {"bag": Decimal(50), "g": Decimal("0.001")}
        ),
        SOAP: SnapshotProduct(SOAP, "SOAP", BaseUnit.EACH),
    },
    sku_index={"MILK-400G": MILK, "RICE-KG": RICE, "SOAP": SOAP},
    aliases={
        ("synthetic-pos", AliasKind.CODE, "m400"): MILK,
        ("synthetic-pos", AliasKind.CODE, "soap"): RICE,
    },  # deliberately conflicting
)


def run(
    spec: dict[str, Any],
    header: Sequence[str],
    rows: Sequence[Sequence[object]],
    active: ActiveIndex | None = None,
    limits: Limits | None = None,
) -> tuple[EvaluationResult, list[RowOutcome], list[Issue]]:
    outcomes: list[RowOutcome] = []
    blanks: list[Issue] = []
    result = evaluate(
        open_stream=opener(csv_bytes(header, rows)),
        spec=MappingProfileSpec.model_validate(spec),
        catalog=CATALOG,
        store_tz=LAGOS,
        now=NOW,
        limits=limits or Limits(),
        load_active=lambda _s, _e: active or ActiveIndex(),
        on_row=outcomes.append,
        on_blank=blanks.append,
    )
    return result, outcomes, blanks


def codes(outcome: RowOutcome) -> set[str]:
    return {i.code.value for i in outcome.issues}


def daily(*rows: tuple[object, ...], **kw: Any) -> list[RowOutcome]:
    return run(daily_profile(), DAILY_HEADER, list(rows), **kw)[1]


# ---------------------------------------------------------------- daily rows


def test_valid_daily_row_is_canonicalized_exactly() -> None:
    [o] = daily(("01/03/2026", "MILK-400G", "2", "carton", "₦4,800.00"))
    assert o.accepted
    c = o.candidate
    assert isinstance(c, SalesCandidate)
    assert (c.product_id, c.business_date, c.granularity) == (MILK, date(2026, 3, 1), "daily")
    assert (c.source_quantity, c.source_unit, c.quantity_base_qty) == (
        Decimal(2),
        "carton",
        Decimal(48),
    )
    assert c.revenue_minor == 480_000
    assert c.currency == "NGN"


@pytest.mark.parametrize(
    ("row", "code"),
    [
        (("2026-03-01", "MILK-400G", "1", "", ""), "invalid_date"),
        (("31/02/2026", "MILK-400G", "1", "", ""), "invalid_date"),
        (("01/03/2026", "MILK-400G", "1e3", "", ""), "invalid_number"),
        (("01/03/2026", "MILK-400G", "one", "", ""), "invalid_number"),
        (("01/03/2026", "MILK-400G", "-1", "", ""), "negative_quantity"),
        (("01/03/2026", "MILK-400G", "1.5", "", ""), "non_integer_discrete_quantity"),
        (("01/03/2026", "MILK-400G", "1", "crate", ""), "unknown_unit"),
        (("01/03/2026", "MILK-400G", "1.0000001", "", ""), "excess_precision"),
        (("01/03/2026", "UNKNOWN-1", "1", "", ""), "unknown_product"),
        (("01/03/2026", "SOAP", "1", "", ""), "ambiguous_product"),
        (("01/03/2026", "", "1", "", ""), "required_value_missing"),
        (("", "MILK-400G", "1", "", ""), "required_value_missing"),
        (("01/03/2026", "MILK-400G", "1", "", "-100"), "negative_revenue"),
        (("01/03/2026", "MILK-400G", "1", "", "100.005"), "excess_precision"),
        (("05/03/2026", "MILK-400G", "1", "", ""), "future_date"),
        (("01/03/2026", "RICE-KG", "0.0005", "g", ""), "excess_precision"),
    ],
)
def test_invalid_rows_are_rejected_with_a_specific_code(row: tuple[str, ...], code: str) -> None:
    [o] = daily(row)
    assert not o.accepted
    assert code in codes(o)


def test_every_problem_in_a_row_is_reported() -> None:
    [o] = daily(("bad-date", "UNKNOWN", "x", "", "-1"))
    assert {"invalid_date", "unknown_product", "invalid_number", "negative_revenue"} <= codes(o)


def test_wrong_column_count_rejects_the_row() -> None:
    [o] = daily(("01/03/2026", "MILK-400G", "1"))
    assert codes(o) == {"wrong_column_count"}


def test_explicit_zero_rows_are_observed_zeros() -> None:
    [o] = daily(("01/03/2026", "MILK-400G", "0", "", "0"))
    assert o.accepted
    assert "zero_quantity_row" in codes(o)


def test_continuous_units_accept_fractions() -> None:
    [o] = daily(("01/03/2026", "RICE-KG", "1.5", "bag", ""))
    assert isinstance(o.candidate, SalesCandidate)
    assert o.candidate.quantity_base_qty == Decimal(75)


def test_formula_like_and_padded_values_are_flagged_not_executed() -> None:
    [o] = daily(("01/03/2026", " MILK-400G ", "=1+1", "", ""))
    assert {"invalid_number", "formula_like_value", "whitespace_trimmed"} <= codes(o)
    assert o.record.cells[2] == "=1+1"  # raw text kept exactly


def test_unsupported_currency_column() -> None:
    spec = daily_profile()
    spec["columns"]["currency"] = {"source_column": "Cur"}
    _, [ok, bad], _ = run(
        spec,
        (*DAILY_HEADER, "Cur"),
        [
            ("01/03/2026", "MILK-400G", "1", "", "", "ngn"),
            ("01/03/2026", "RICE-KG", "1", "", "", "USD"),
        ],
    )
    assert ok.accepted
    assert "unsupported_currency" in codes(bad)


@pytest.mark.invariant("I-D4")
@pytest.mark.invariant("I-D15")
def test_duplicate_identity_rejects_every_row_of_the_group() -> None:
    outcomes = daily(
        ("01/03/2026", "MILK-400G", "1", "", ""),
        ("01/03/2026", "M400", "2", "", ""),  # alias of the same product
        ("01/03/2026", "RICE-KG", "1", "", ""),
    )
    assert [o.accepted for o in outcomes] == [False, False, True]
    assert all("duplicate_identity_in_file" in codes(o) for o in outcomes[:2])


def test_blank_lines_are_reported_but_are_not_rows() -> None:
    data = csv_bytes(DAILY_HEADER, [("01/03/2026", "MILK-400G", "1", "", "")]) + b"\r\n,,,,\r\n"
    outcomes: list[RowOutcome] = []
    blanks: list[Issue] = []
    result = evaluate(
        open_stream=opener(data),
        spec=MappingProfileSpec.model_validate(daily_profile()),
        catalog=CATALOG,
        store_tz=LAGOS,
        now=NOW,
        limits=Limits(),
        load_active=lambda _s, _e: ActiveIndex(),
        on_row=outcomes.append,
        on_blank=blanks.append,
    )
    assert result.profile.rows_total == 1
    # Two consecutive blank lines are one run: one issue, exact totals in the profile.
    assert [b.code for b in blanks] == [IssueCode.BLANK_LINE_SKIPPED]
    assert blanks[0].details == {"first_line": 4, "last_line": 5, "count": 2}
    profile = result.profile.to_json()
    assert (profile["blank_lines_skipped"], profile["blank_line_runs"]) == (2, 1)


# ---------------------------------------------------------------- headers


def test_missing_mapped_column_fails_the_file() -> None:
    with pytest.raises(FileLevelError) as info:
        run(
            daily_profile(),
            ("Date", "Item Code", "Quantity", "Unit", "Amount"),
            [("01/03/2026", "MILK-400G", "1", "", "")],
        )
    assert info.value.code is IssueCode.REQUIRED_COLUMN_MISSING
    assert info.value.details["columns"] == ["Qty"]


def test_duplicate_mapped_header_is_ambiguous() -> None:
    with pytest.raises(FileLevelError) as info:
        run(
            daily_profile(),
            ("Date", "Item Code", "Qty", "Qty", "Unit", "Amount"),
            [("01/03/2026", "MILK-400G", "1", "2", "", "")],
        )
    assert info.value.code is IssueCode.DUPLICATE_HEADER


def test_case_insensitive_headers_can_also_collide() -> None:
    spec = daily_profile(
        file={
            "encoding": "utf-8",
            "delimiter": ",",
            "header_row": 2,
            "header_case_insensitive": True,
        }
    )
    _, [o], _ = run(
        spec,
        ("DATE", "item code", "QTY", "unit", "amount"),
        [("01/03/2026", "MILK-400G", "1", "", "")],
    )
    assert o.accepted
    with pytest.raises(FileLevelError) as info:
        run(
            spec,
            ("Date", "DATE", "Item Code", "Qty", "Unit", "Amount"),
            [("01/03/2026", "01/03/2026", "MILK-400G", "1", "", "")],
        )
    assert info.value.code is IssueCode.DUPLICATE_HEADER


def test_unmapped_duplicate_headers_are_harmless() -> None:
    _, [o], _ = run(
        daily_profile(),
        (*DAILY_HEADER, "Note", "Note"),
        [("01/03/2026", "MILK-400G", "1", "", "", "a", "b")],
    )
    assert o.accepted


# ---------------------------------------------------------------- receipt lines


def lines(
    *rows: tuple[object, ...], line_id: bool = True, active: ActiveIndex | None = None
) -> list[RowOutcome]:
    return run(lines_profile(line_id=line_id), LINES_HEADER, list(rows), active=active)[1]


def test_line_business_date_is_local_to_the_store() -> None:
    # 23:30 UTC on 28 Feb is 00:30 on 1 March in Lagos (UTC+1).
    spec = lines_profile(datetime_format="%Y-%m-%d %H:%M:%S%z")
    _, [o], _ = run(
        spec,
        LINES_HEADER,
        [("R1", "1", "2026-02-28 23:30:00+0000", "MILK-400G", "1", "100", "100")],
    )
    assert isinstance(o.candidate, SalesCandidate)
    assert o.candidate.business_date == date(2026, 3, 1)
    assert o.candidate.sold_at == datetime(2026, 2, 28, 23, 30, tzinfo=UTC)


def test_revenue_price_mismatch_is_a_warning_only() -> None:
    [o] = lines(("R1", "1", "2026-03-01 10:00:00", "MILK-400G", "2", "100", "150"))
    assert o.accepted
    assert "revenue_price_mismatch" in codes(o)


def test_same_receipt_line_twice_is_a_duplicate() -> None:
    row = ("R1", "1", "2026-03-01 10:00:00", "MILK-400G", "1", "100", "100")
    assert [o.accepted for o in lines(row, row)] == [False, False]


def test_lines_without_ids_never_count_as_duplicates_within_a_file() -> None:
    row = ("R1", "1", "2026-03-01 10:00:00", "MILK-400G", "1", "100", "100")
    assert [o.accepted for o in lines(row, row, line_id=False)] == [True, True]


# ---------------------------------------------------------------- committed-data conflicts

BATCH = uuid4()
D1 = date(2026, 3, 1)


@pytest.mark.parametrize(
    ("active", "code"),
    [
        (ActiveIndex(daily={(MILK, D1): BATCH}), "conflicts_with_committed"),
        (ActiveIndex(line_product_dates={(MILK, D1): BATCH}), "granularity_conflict"),
        (ActiveIndex(covered_dates={D1: BATCH}), "date_covered_by_other_batch"),
    ],
)
def test_daily_rows_conflict_with_committed_data(active: ActiveIndex, code: str) -> None:
    [o] = daily(("01/03/2026", "MILK-400G", "1", "", ""), active=active)
    assert not o.accepted
    assert code in codes(o)
    assert o.issues[-1].details["conflicting_batch_id"] == str(BATCH)


@pytest.mark.parametrize(
    ("active", "line_id", "code"),
    [
        (ActiveIndex(daily={(MILK, D1): BATCH}), True, "granularity_conflict"),
        (
            ActiveIndex(line_ids={(D1, encode_line_id(["R1", "1"])): BATCH}),
            True,
            "conflicts_with_committed",
        ),
        (ActiveIndex(unidentified_line_dates={D1: BATCH}), True, "overlapping_unidentified_lines"),
        (ActiveIndex(identified_line_dates={D1: BATCH}), False, "overlapping_unidentified_lines"),
        (ActiveIndex(unidentified_line_dates={D1: BATCH}), False, "overlapping_unidentified_lines"),
    ],
)
def test_lines_conflict_with_committed_data(active: ActiveIndex, line_id: bool, code: str) -> None:
    [o] = lines(
        ("R1", "1", "2026-03-01 10:00:00", "MILK-400G", "1", "100", "100"),
        line_id=line_id,
        active=active,
    )
    assert code in codes(o)


def test_lines_with_ids_coexist_with_other_identified_lines() -> None:
    active = ActiveIndex(
        identified_line_dates={D1: BATCH}, line_ids={(D1, encode_line_id(["R9", "1"])): BATCH}
    )
    [o] = lines(("R1", "1", "2026-03-01 10:00:00", "MILK-400G", "1", "100", "100"), active=active)
    assert o.accepted


# ---------------------------------------------------------------- inventory


def test_inventory_snapshot_instant_and_zero_on_hand() -> None:
    _, [zero, some], _ = run(
        inventory_profile(),
        INVENTORY_HEADER,
        [
            ("2026-03-01", "MILK-400G", "0"),
            ("2026-03-01", "RICE-KG", "12.5"),
        ],
    )
    assert isinstance(zero.candidate, InventoryCandidate)
    assert zero.candidate.observed_at == datetime(2026, 3, 1, 20, 0, tzinfo=UTC)  # 21:00 Lagos
    assert "zero_on_hand" in codes(zero)
    assert isinstance(some.candidate, InventoryCandidate)
    assert some.candidate.on_hand_base_qty == Decimal("12.5")


def test_inventory_conflicts_on_product_and_instant() -> None:
    instant = datetime(2026, 3, 1, 20, 0, tzinfo=UTC)
    _, [o], _ = run(
        inventory_profile(),
        INVENTORY_HEADER,
        [("2026-03-01", "MILK-400G", "3")],
        active=ActiveIndex(inventory={(MILK, instant): BATCH}),
    )
    assert "conflicts_with_committed" in codes(o)


# ---------------------------------------------------------------- quality profile


def test_quality_profile_counts_and_rejected_dates() -> None:
    result, _, _ = run(
        daily_profile(),
        DAILY_HEADER,
        [
            ("01/03/2026", "MILK-400G", "2", "", "200"),
            ("01/03/2026", "UNKNOWN", "1", "", ""),
            ("28/02/2026", "RICE-KG", "0", "", ""),
            ("not-a-date", "RICE-KG", "1", "", ""),
        ],
    )
    p = result.profile.to_json()
    assert (p["rows_total"], p["rows_accepted"], p["rows_rejected"]) == (4, 2, 2)
    assert p["dates_with_rejected_rows"] == ["2026-03-01"]
    assert p["rejected_rows_without_date"] == 1
    assert p["issues_by_code"]["unknown_product"] == 1
    assert p["zero_quantity_rows"] == 1
    assert p["quantity_base_total"] == "2"
    assert p["revenue_minor_total"] == 20_000
    assert p["value_kind"] == "observed"


def test_result_hash_is_deterministic_and_content_sensitive() -> None:
    rows = [("01/03/2026", "MILK-400G", "2", "", "")]
    first, _, _ = run(daily_profile(), DAILY_HEADER, rows)
    second, _, _ = run(daily_profile(), DAILY_HEADER, rows)
    changed, _, _ = run(daily_profile(), DAILY_HEADER, [("01/03/2026", "MILK-400G", "3", "", "")])
    assert first.result_sha256 == second.result_sha256
    assert first.result_sha256 != changed.result_sha256


# ---------------------------------------------------------------- coverage


def _claim(start: str, end: str, **kw: Any) -> None:
    args: dict[str, Any] = {
        "kind": DatasetKind.SALES_DAILY,
        "today": date(2026, 3, 2),
        "rejected_dates": [],
        "rejected_rows_without_date": 0,
        "active_coverage": [],
        "other_batches_with_sales": [],
    }
    args.update(kw)
    check_coverage_claim(CoverageClaim(date.fromisoformat(start), date.fromisoformat(end)), **args)


def test_valid_coverage_claim() -> None:
    _claim("2026-02-01", "2026-02-28")


@pytest.mark.invariant("I-D5")
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"kind": DatasetKind.INVENTORY_SNAPSHOT}, "coverage_on_inventory"),
        ({"rejected_dates": [date(2026, 2, 10)]}, "coverage_blocked_by_rejections"),
        ({"rejected_rows_without_date": 1}, "coverage_blocked_by_rejections"),
        ({"active_coverage": [(date(2026, 2, 28), date(2026, 3, 1))]}, "coverage_overlap"),
        ({"other_batches_with_sales": [date(2026, 2, 3)]}, "coverage_overlaps_other_data"),
    ],
)
def test_coverage_is_refused_when_it_could_fabricate_zeros(
    change: dict[str, Any], code: str
) -> None:
    with pytest.raises(CoverageRejected) as info:
        _claim("2026-02-01", "2026-02-28", **change)
    assert info.value.code == code


@pytest.mark.parametrize(
    ("start", "end"),
    [("2026-02-10", "2026-02-01"), ("2026-03-01", "2026-03-03"), ("2025-01-01", "2026-02-01")],
)
def test_invalid_coverage_ranges(start: str, end: str) -> None:
    with pytest.raises(CoverageRejected, match="invalid_coverage_range"):
        _claim(start, end)


def test_rejected_dates_outside_the_claim_do_not_block_it() -> None:
    _claim("2026-02-01", "2026-02-09", rejected_dates=[date(2026, 2, 10)])


# ---------------------------------------------------------------- daily fold


@pytest.mark.invariant("I-D14")
def test_fold_distinguishes_observed_zero_missing_and_stockouts() -> None:
    p = uuid4()
    b = uuid4()
    entries = fold_daily_sales(
        product_ids=[p],
        start=date(2026, 2, 1),
        end=date(2026, 2, 4),
        aggregates=[
            SalesAggregate(p, date(2026, 2, 1), Decimal(5), 1, True, (b,)),
            SalesAggregate(p, date(2026, 2, 2), Decimal(7), 3, False, (b,)),
        ],
        coverage=[(date(2026, 2, 1), date(2026, 2, 3))],
        inventory=[
            InventoryEvidence(p, date(2026, 2, 3), 2, 1),
            InventoryEvidence(p, date(2026, 2, 4), 1, 0),
        ],
    )
    by_day = {e.business_date.day: e for e in entries}
    assert (by_day[1].status, by_day[1].quantity_base_qty, by_day[1].value_kind) == (
        DailySalesStatus.OBSERVED,
        Decimal(5),
        "observed",
    )
    assert (by_day[2].status, by_day[2].value_kind) == (DailySalesStatus.OBSERVED, "derived")
    assert (by_day[3].status, by_day[3].quantity_base_qty) == (
        DailySalesStatus.OBSERVED_ZERO,
        Decimal(0),
    )
    assert by_day[3].censoring is CensoringFlag.POSSIBLY_CENSORED
    assert (by_day[4].status, by_day[4].quantity_base_qty) == (DailySalesStatus.MISSING, None)
    assert by_day[4].censoring is CensoringFlag.NO_STOCKOUT_OBSERVED
    assert by_day[1].censoring is CensoringFlag.NO_INVENTORY_EVIDENCE


def test_remaining_row_codes_are_reachable() -> None:
    long_cell = "x" * 5_000
    [too_long] = daily(("01/03/2026", long_cell, "1", "", ""))
    assert codes(too_long) == {"cell_too_long"}
    [huge] = daily(("01/03/2026", "MILK-400G", "100000000000000000", "carton", ""))
    assert "quantity_out_of_range" in codes(huge)  # 2.4e18 base units overflow
    [huge_source] = daily(("01/03/2026", "RICE-KG", "1" + "0" * 20, "g", ""))
    assert "quantity_out_of_range" in codes(huge_source)  # 1e17 kg fits; 1e20 g does not
    [negative_price] = lines(("R1", "1", "2026-03-01 10:00:00", "MILK-400G", "1", "-5", "5"))
    assert "negative_price" in codes(negative_price)


def test_every_issue_code_is_exercised_by_some_test() -> None:
    """Meta-test: each validation code appears in the test suite (task 15)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = "".join(p.read_text(encoding="utf-8") for p in root.rglob("*.py"))
    missing = [c.value for c in IssueCode if f'"{c.value}"' not in text and c.name not in text]
    assert missing == []
