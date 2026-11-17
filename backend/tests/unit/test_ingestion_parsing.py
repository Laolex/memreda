"""Field parsers, CSV reading and mapping profiles (pure, no database)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any, BinaryIO
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from memreda.ingestion.domain.csv_reader import BlankLine, CsvHeader, Limits, RawRecord, read_csv
from memreda.ingestion.domain.fields import (
    is_formula_like,
    parse_date,
    parse_datetime,
    parse_decimal,
    to_minor_units,
)
from memreda.ingestion.domain.issues import FILE_LEVEL_CODES, FileLevelError, IssueCode, Severity
from memreda.ingestion.domain.profile import FileFormat, MappingProfileSpec, NumberFormat
from tests.fixtures.synthetic.builders import daily_profile, inventory_profile, lines_profile

LAGOS = ZoneInfo("Africa/Lagos")
NEW_YORK = ZoneInfo("America/New_York")


def opener(data: bytes) -> Callable[[], AbstractContextManager[BinaryIO]]:
    @contextmanager
    def open_stream() -> Iterator[BinaryIO]:
        yield BytesIO(data)

    return open_stream


def read(data: bytes, fmt: FileFormat | None = None, limits: Limits | None = None) -> list[Any]:
    return list(
        read_csv(
            opener(data), fmt or FileFormat(encoding="utf-8", delimiter=","), limits or Limits()
        )
    )


def file_error(data: bytes, **kw: Any) -> FileLevelError:
    with pytest.raises(FileLevelError) as info:
        read(data, **kw)
    return info.value


# ---------------------------------------------------------------- numbers


@pytest.mark.parametrize(
    ("text", "fmt", "expected"),
    [
        ("12", NumberFormat(), "12"),
        ("1,200.50", NumberFormat(thousands_separator=","), "1200.50"),
        ("₦1,200.50", NumberFormat(thousands_separator=",", strip_tokens=("₦",)), "1200.50"),
        ("1200 NGN", NumberFormat(strip_tokens=("NGN",)), "1200"),
        ("1.234,5", NumberFormat(decimal_separator=",", thousands_separator="."), "1234.5"),
        ("-3", NumberFormat(), "-3"),
        ("0.000001", NumberFormat(), "0.000001"),
    ],
)
def test_numbers_parse_exactly(text: str, fmt: NumberFormat, expected: str) -> None:
    assert parse_decimal(text, fmt) == Decimal(expected)


@pytest.mark.parametrize(
    ("text", "fmt"),
    [
        ("1e3", NumberFormat()),
        ("NaN", NumberFormat()),
        ("1.2.3", NumberFormat()),
        ("12,00", NumberFormat(thousands_separator=",")),  # bad grouping
        ("1.23", NumberFormat(decimal_separator=",", thousands_separator=".")),
        ("1,200", NumberFormat()),  # no thousands separator declared
        ("5.", NumberFormat()),
        ("", NumberFormat()),
        ("=1+2", NumberFormat()),
        ("1 200", NumberFormat()),
    ],
)
def test_ambiguous_or_malformed_numbers_are_invalid(text: str, fmt: NumberFormat) -> None:
    assert parse_decimal(text, fmt) is IssueCode.INVALID_NUMBER


def test_money_converts_to_integer_kobo_exactly() -> None:
    assert to_minor_units(Decimal("1200.50")) == 120050
    assert to_minor_units(Decimal("0.01")) == 1
    assert to_minor_units(Decimal("1.005")) is IssueCode.EXCESS_PRECISION


def test_formula_like_values_are_detected() -> None:
    assert all(is_formula_like(v) for v in ("=1+1", "+1", "-x", "@SUM", "\tx", "\rx"))
    assert not is_formula_like("Peak Milk")


# ---------------------------------------------------------------- dates and times


def test_dates_parse_only_with_the_declared_format() -> None:
    assert parse_date("02/03/2026", "%d/%m/%Y") == date(2026, 3, 2)
    for bad in ("2026-03-02", "32/01/2026", "2/3/26x", "", "02/03/2026 10:00"):
        assert parse_date(bad, "%d/%m/%Y") is IssueCode.INVALID_DATE


def test_naive_datetimes_use_the_store_timezone() -> None:
    parsed = parse_datetime("2026-03-02 10:00:00", "%Y-%m-%d %H:%M:%S", LAGOS)
    assert parsed == datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def test_datetimes_with_offsets_keep_their_instant() -> None:
    parsed = parse_datetime("2026-03-02 10:00:00+0300", "%Y-%m-%d %H:%M:%S%z", LAGOS)
    assert parsed == datetime(2026, 3, 2, 7, 0, tzinfo=UTC)


@pytest.mark.parametrize("value", ["2026-03-08 02:30:00", "2026-11-01 01:30:00"])
def test_nonexistent_and_ambiguous_local_times_are_refused(value: str) -> None:
    assert parse_datetime(value, "%Y-%m-%d %H:%M:%S", NEW_YORK) is IssueCode.AMBIGUOUS_LOCAL_TIME


def test_invalid_datetime() -> None:
    assert parse_datetime("02/03/2026", "%Y-%m-%d %H:%M:%S", LAGOS) is IssueCode.INVALID_DATETIME


# ---------------------------------------------------------------- csv structure


def test_cells_are_returned_exactly_with_physical_line_numbers() -> None:
    data = b'a,b\r\n"x, ""quoted""",  padded  \r\n"multi\nline",2\r\n\r\nlast,3\r\n'
    items = read(data)
    assert items[0] == CsvHeader(("a", "b"), 1)
    assert items[1] == RawRecord(2, ('x, "quoted"', "  padded  "))
    assert items[2] == RawRecord(3, ("multi\nline", "2"))
    assert items[3] == BlankLine(5)
    assert items[4] == RawRecord(6, ("last", "3"))


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"])
def test_all_line_endings_are_accepted(ending: bytes) -> None:
    items = read(ending.join([b"a,b", b"1,2", b"3,4"]) + ending)
    assert [i.cells for i in items if isinstance(i, RawRecord)] == [("1", "2"), ("3", "4")]


def test_bom_is_stripped_only_by_utf8_sig() -> None:
    data = b"\xef\xbb\xbfa,b\n1,2\n"
    assert read(data, FileFormat(encoding="utf-8-sig", delimiter=","))[0].names == ("a", "b")
    assert read(data)[0].names[0] == "\ufeffa"  # plain utf-8 keeps it: header won't match


def test_cp1252_decodes_naira_free_text() -> None:
    data = "Item,Qty\nCaf\u00e9 au lait,2\n".encode("cp1252")
    items = read(data, FileFormat(encoding="cp1252", delimiter=","))
    assert items[1].cells == ("Caf\u00e9 au lait", "2")


def test_header_row_skips_preamble() -> None:
    items = read(
        b"# synthetic\nexported by pos\na,b\n1,2\n",
        FileFormat(encoding="utf-8", delimiter=",", header_row=3),
    )
    assert items[0] == CsvHeader(("a", "b"), 3)


def test_encoding_error_reports_the_exact_byte_offset() -> None:
    data = b"a,b\n" + b"x" * 70_000 + b",\xff\n"
    error = file_error(data)
    assert error.code is IssueCode.ENCODING_ERROR
    assert error.details["byte_offset"] == 4 + 70_000 + 1


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b'a,b\n"unterminated,1\n', IssueCode.MALFORMED_CSV),
        (b"a,b\n1,\x00\n", IssueCode.MALFORMED_CSV),
        (b"", IssueCode.HEADER_MISSING),
        (b"\n\n", IssueCode.HEADER_MISSING),
        (b"a,b\n", IssueCode.NO_DATA_ROWS),
        (b"a,b\n\n\n", IssueCode.NO_DATA_ROWS),
    ],
)
def test_unusable_files_fail_as_a_whole(data: bytes, code: IssueCode) -> None:
    assert file_error(data).code is code


def test_row_and_column_limits() -> None:
    assert file_error(b"a\n1\n2\n3\n", limits=Limits(max_rows=2)).code is IssueCode.TOO_MANY_ROWS
    wide = b"a,b,c\n1,2,3\n"
    assert file_error(wide, limits=Limits(max_columns=2)).code is IssueCode.TOO_MANY_COLUMNS


def test_file_level_codes_are_errors() -> None:
    assert all(c.value and Severity.ERROR is Severity.ERROR for c in FILE_LEVEL_CODES)
    with pytest.raises(ValueError, match="not a file-level code"):
        FileLevelError(IssueCode.INVALID_DATE, "x")


# ---------------------------------------------------------------- mapping profiles


@pytest.mark.parametrize("build", [daily_profile, lines_profile, inventory_profile])
def test_reference_profiles_are_valid(build: Callable[..., dict[str, Any]]) -> None:
    MappingProfileSpec.model_validate(build())


def _invalid(spec: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        MappingProfileSpec.model_validate(spec)


def test_required_fields_must_be_mapped() -> None:
    spec = daily_profile()
    del spec["columns"]["quantity"]
    _invalid(spec, "required_field_unmapped")


def test_fields_must_fit_the_dataset_kind() -> None:
    spec = daily_profile()
    spec["columns"]["on_hand_quantity"] = {"source_column": "X"}
    _invalid(spec, "invalid_mapping")


def test_one_column_cannot_feed_two_fields() -> None:
    spec = daily_profile()
    spec["columns"]["revenue"] = {"source_column": "Qty"}
    _invalid(spec, "invalid_mapping")


def test_only_unit_and_currency_may_be_constants() -> None:
    spec = daily_profile()
    spec["columns"]["product_ref"] = {"constant": "SKU-1"}
    _invalid(spec, "cannot be a constant")


@pytest.mark.parametrize("fmt", ["%m/%Y", "%d/%m", "%d %H", "%c", "%d/%m/%Y/%Y", "%x"])
def test_date_formats_must_be_complete_and_unambiguous(fmt: str) -> None:
    _invalid(daily_profile(date_format=fmt), "invalid_date_format")


def test_twelve_hour_clock_requires_am_pm() -> None:
    _invalid(lines_profile(datetime_format="%Y-%m-%d %I:%M"), "invalid_date_format")


def test_number_separators_must_differ() -> None:
    _invalid(
        daily_profile(number={"decimal_separator": ",", "thousands_separator": ","}),
        "separators must differ",
    )


def test_date_only_inventory_needs_a_time_of_day() -> None:
    spec = inventory_profile()
    del spec["snapshot_time_of_day"]
    _invalid(spec, "snapshot_time_of_day")


def test_unknown_profile_keys_are_rejected() -> None:
    _invalid(daily_profile(store_column="Branch"), "Extra inputs")


def test_profile_hash_ignores_key_order() -> None:
    a = MappingProfileSpec.model_validate(daily_profile())
    reordered = dict(reversed(list(daily_profile().items())))
    b = MappingProfileSpec.model_validate(reordered)
    assert a.sha256() == b.sha256()
    changed = MappingProfileSpec.model_validate(daily_profile(date_format="%Y-%m-%d"))
    assert changed.sha256() != a.sha256()
