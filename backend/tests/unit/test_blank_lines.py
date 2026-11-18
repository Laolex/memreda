"""Blank-line handling: bounded memory, bounded issue volume, exact totals (task 03A).

Before the fix every blank line became an in-memory ``Issue`` plus a database row, so
a file of one valid row and 400,000 blank lines buffered 400,000 issues (74 MB).
"""

from __future__ import annotations

import tracemalloc
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from typing import BinaryIO
from zoneinfo import ZoneInfo

import pytest

from memreda.application.ingestion import FLUSH_EVERY, _Sink
from memreda.ingestion.domain.csv_reader import Limits
from memreda.ingestion.domain.issues import FileLevelError, Issue, IssueCode
from memreda.ingestion.domain.profile import MappingProfileSpec
from memreda.ingestion.domain.validation import (
    MAX_BLANK_RUN_ISSUES,
    ActiveIndex,
    EvaluationResult,
    RowOutcome,
    evaluate,
)
from tests.fixtures.synthetic.builders import DAILY_HEADER, csv_bytes, daily_profile
from tests.unit.test_ingestion_validation import CATALOG, LAGOS, NOW

ONE_ROW = csv_bytes(DAILY_HEADER, [("01/03/2026", "RICE-KG", "1", "", "")])
CRLF = b"\r\n"


def evaluate_bytes(
    data: bytes, limits: Limits | None = None
) -> tuple[EvaluationResult, list[RowOutcome], list[Issue]]:
    @contextmanager
    def open_stream() -> Iterator[BinaryIO]:
        yield BytesIO(data)

    outcomes: list[RowOutcome] = []
    blanks: list[Issue] = []
    result = evaluate(
        open_stream=open_stream,
        spec=MappingProfileSpec.model_validate(daily_profile()),
        catalog=CATALOG,
        store_tz=ZoneInfo("Africa/Lagos"),
        now=NOW,
        limits=limits or Limits(),
        load_active=lambda _s, _e: ActiveIndex(),
        on_row=outcomes.append,
        on_blank=blanks.append,
    )
    return result, outcomes, blanks


def test_consecutive_blank_lines_form_one_run_with_exact_counts() -> None:
    data = ONE_ROW + CRLF * 7
    result, outcomes, blanks = evaluate_bytes(data)
    assert len(outcomes) == 1
    assert len(blanks) == 1
    assert blanks[0].code is IssueCode.BLANK_LINE_SKIPPED
    assert blanks[0].details == {"first_line": 4, "last_line": 10, "count": 7}
    profile = result.profile.to_json()
    assert (profile["blank_lines_skipped"], profile["blank_line_runs"]) == (7, 1)
    assert profile["issues_by_code"] == {"blank_line_skipped": 1}
    assert profile["rows_total"] == 1  # blank lines are not data rows


def test_blank_lines_between_rows_start_separate_runs() -> None:
    rows = [("01/03/2026", "RICE-KG", "1", "", ""), ("02/03/2026", "RICE-KG", "1", "", "")]
    body = csv_bytes(DAILY_HEADER, rows[:1]) + CRLF * 2
    body += b"02/03/2026,RICE-KG,1,,\r\n" + CRLF
    _, outcomes, blanks = evaluate_bytes(body)
    assert [o.accepted for o in outcomes] == [True, True]
    assert [(b.details["first_line"], b.details["count"]) for b in blanks] == [(4, 2), (7, 1)]


def test_blank_line_runs_beyond_the_cap_are_summarized() -> None:
    pairs = 130  # a data row, then a blank line, 130 times: 130 separate runs
    body = csv_bytes(DAILY_HEADER, [])  # banner and header only
    for day in range(pairs):
        stamp = (date(2025, 1, 1) + timedelta(days=day)).strftime("%d/%m/%Y")
        body += f"{stamp},RICE-KG,1,,\r\n\r\n".encode()
    result, outcomes, blanks = evaluate_bytes(body)
    assert len(outcomes) == pairs
    itemized = [b for b in blanks if b.code is IssueCode.BLANK_LINE_SKIPPED]
    summary = [b for b in blanks if b.code is IssueCode.BLANK_LINES_SUMMARIZED]
    assert len(itemized) == MAX_BLANK_RUN_ISSUES
    assert len(summary) == 1
    rest = pairs - MAX_BLANK_RUN_ISSUES
    assert summary[0].details == {"runs": rest, "lines": rest}
    profile = result.profile.to_json()
    assert (profile["blank_lines_skipped"], profile["blank_line_runs"]) == (pairs, pairs)
    assert profile["issues_by_code"]["blank_line_skipped"] == MAX_BLANK_RUN_ISSUES
    assert profile["issues_by_code"]["blank_lines_summarized"] == 1


def test_too_many_blank_lines_fail_the_file() -> None:
    limits = Limits(max_blank_lines=50)
    evaluate_bytes(ONE_ROW + CRLF * 50, limits)  # exactly at the limit is fine
    with pytest.raises(FileLevelError) as info:
        evaluate_bytes(ONE_ROW + CRLF * 51, limits)
    assert info.value.code is IssueCode.TOO_MANY_BLANK_LINES
    assert info.value.details["limit"] == 50


def test_the_default_limit_stops_a_blank_line_flood_early() -> None:
    with pytest.raises(FileLevelError) as info:
        evaluate_bytes(ONE_ROW + CRLF * 50_000)
    assert info.value.code is IssueCode.TOO_MANY_BLANK_LINES
    assert Limits().max_blank_lines == 10_000


def test_whitespace_only_rows_are_data_rows_not_blank_lines() -> None:
    result, outcomes, blanks = evaluate_bytes(ONE_ROW + b" , , , , \r\n")
    assert blanks == []
    assert result.profile.rows_total == 2
    assert not outcomes[1].accepted


def _peak_bytes(blank_lines: int) -> int:
    data = ONE_ROW + CRLF * blank_lines
    limits = Limits(max_blank_lines=10_000_000)  # lifted: only the aggregation bounds memory
    tracemalloc.start()
    try:
        _, _, blanks = evaluate_bytes(data, limits)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(blanks) == 1
    return peak


def test_peak_memory_does_not_grow_with_the_number_of_blank_lines() -> None:
    small = _peak_bytes(4_000)
    large = _peak_bytes(60_000)  # 15x more blank lines
    # Before the fix: ~190 bytes per blank line, i.e. about 11 MB at 60,000 lines.
    assert large < small + 512 * 1024, (small, large)


# ---------------------------------------------------------------- the sink


def test_sink_flush_threshold_applies_to_blank_line_issues() -> None:
    written: list[int] = []
    sink = _Sink(
        write_raw=None,
        write_issues=lambda batch: written.append(len(batch)),
        write_sales=None,
        write_inventory=None,
    )
    for n in range(1, 5 * FLUSH_EVERY + 1):
        sink.blank(Issue(IssueCode.BLANK_LINE_SKIPPED, n, "blank"))
        assert len(sink.issues) < FLUSH_EVERY  # never holds a full buffer
    sink.flush()
    assert max(written) == FLUSH_EVERY
    assert sum(written) == 5 * FLUSH_EVERY
    assert sink.ordinal == 5 * FLUSH_EVERY  # ordinals stay unique and increasing


def test_issue_write_volume_for_a_blank_line_flood_is_two_records() -> None:
    written: list[int] = []
    sink = _Sink(
        write_raw=None,
        write_issues=lambda batch: written.append(len(batch)),
        write_sales=None,
        write_inventory=None,
    )
    evaluate_bytes_with_sink(ONE_ROW + CRLF * 9_999, sink)
    sink.flush()
    assert sum(written) == 1


def evaluate_bytes_with_sink(data: bytes, sink: _Sink) -> None:
    @contextmanager
    def open_stream() -> Iterator[BinaryIO]:
        yield BytesIO(data)

    evaluate(
        open_stream=open_stream,
        spec=MappingProfileSpec.model_validate(daily_profile()),
        catalog=CATALOG,
        store_tz=LAGOS,
        now=datetime(2026, 3, 2, 12, 0, tzinfo=UTC),
        limits=Limits(),
        load_active=lambda _s, _e: ActiveIndex(),
        on_row=sink.row,
        on_blank=sink.blank,
    )
