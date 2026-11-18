"""The closed catalogue of validation codes. Each code has one fixed severity."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    ERROR = "error"  # row rejected (or, for file-level codes, batch failed)
    WARNING = "warning"  # row accepted, flagged
    INFO = "info"  # row accepted


class IssueCode(StrEnum):
    # File level: the batch fails, no row is accepted.
    ENCODING_ERROR = "encoding_error"
    MALFORMED_CSV = "malformed_csv"
    HEADER_MISSING = "header_missing"
    REQUIRED_COLUMN_MISSING = "required_column_missing"
    DUPLICATE_HEADER = "duplicate_header"
    TOO_MANY_ROWS = "too_many_rows"
    TOO_MANY_COLUMNS = "too_many_columns"
    NO_DATA_ROWS = "no_data_rows"
    TOO_MANY_BLANK_LINES = "too_many_blank_lines"

    # Row level errors: the row is rejected.
    WRONG_COLUMN_COUNT = "wrong_column_count"
    CELL_TOO_LONG = "cell_too_long"
    REQUIRED_VALUE_MISSING = "required_value_missing"
    INVALID_DATE = "invalid_date"
    INVALID_DATETIME = "invalid_datetime"
    AMBIGUOUS_LOCAL_TIME = "ambiguous_local_time"
    INVALID_NUMBER = "invalid_number"
    EXCESS_PRECISION = "excess_precision"
    QUANTITY_OUT_OF_RANGE = "quantity_out_of_range"
    NEGATIVE_QUANTITY = "negative_quantity"
    NEGATIVE_REVENUE = "negative_revenue"
    NEGATIVE_PRICE = "negative_price"
    NON_INTEGER_DISCRETE_QUANTITY = "non_integer_discrete_quantity"
    UNKNOWN_PRODUCT = "unknown_product"
    AMBIGUOUS_PRODUCT = "ambiguous_product"
    UNKNOWN_UNIT = "unknown_unit"
    UNSUPPORTED_CURRENCY = "unsupported_currency"
    FUTURE_DATE = "future_date"
    DUPLICATE_IDENTITY_IN_FILE = "duplicate_identity_in_file"
    CONFLICTS_WITH_COMMITTED = "conflicts_with_committed"
    GRANULARITY_CONFLICT = "granularity_conflict"
    OVERLAPPING_UNIDENTIFIED_LINES = "overlapping_unidentified_lines"
    DATE_COVERED_BY_OTHER_BATCH = "date_covered_by_other_batch"

    # Warnings: accepted, flagged for review.
    REVENUE_PRICE_MISMATCH = "revenue_price_mismatch"

    # Info.
    FORMULA_LIKE_VALUE = "formula_like_value"
    WHITESPACE_TRIMMED = "whitespace_trimmed"
    ZERO_QUANTITY_ROW = "zero_quantity_row"
    ZERO_ON_HAND = "zero_on_hand"
    BLANK_LINE_SKIPPED = "blank_line_skipped"
    BLANK_LINES_SUMMARIZED = "blank_lines_summarized"


FILE_LEVEL_CODES = frozenset(
    {
        IssueCode.ENCODING_ERROR,
        IssueCode.MALFORMED_CSV,
        IssueCode.HEADER_MISSING,
        IssueCode.REQUIRED_COLUMN_MISSING,
        IssueCode.DUPLICATE_HEADER,
        IssueCode.TOO_MANY_ROWS,
        IssueCode.TOO_MANY_COLUMNS,
        IssueCode.NO_DATA_ROWS,
        IssueCode.TOO_MANY_BLANK_LINES,
    }
)
_WARNINGS = frozenset({IssueCode.REVENUE_PRICE_MISMATCH})
_INFOS = frozenset(
    {
        IssueCode.FORMULA_LIKE_VALUE,
        IssueCode.WHITESPACE_TRIMMED,
        IssueCode.ZERO_QUANTITY_ROW,
        IssueCode.ZERO_ON_HAND,
        IssueCode.BLANK_LINE_SKIPPED,
        IssueCode.BLANK_LINES_SUMMARIZED,
    }
)

# Codes that reject a row because of other data (in the file or committed).
CONFLICT_CODES = frozenset(
    {
        IssueCode.CONFLICTS_WITH_COMMITTED,
        IssueCode.GRANULARITY_CONFLICT,
        IssueCode.OVERLAPPING_UNIDENTIFIED_LINES,
        IssueCode.DATE_COVERED_BY_OTHER_BATCH,
    }
)


def severity_of(code: IssueCode) -> Severity:
    if code in _WARNINGS:
        return Severity.WARNING
    if code in _INFOS:
        return Severity.INFO
    return Severity.ERROR


@dataclass(frozen=True, slots=True)
class Issue:
    code: IssueCode
    line_number: int | None
    message: str
    column: str | None = None
    raw_value: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def severity(self) -> Severity:
        return severity_of(self.code)


class FileLevelError(Exception):
    """The whole file is unusable. The batch fails; no row is accepted."""

    def __init__(self, code: IssueCode, message: str, **details: Any) -> None:
        if code not in FILE_LEVEL_CODES:
            raise ValueError(f"{code} is not a file-level code")
        super().__init__(code.value)
        self.code = code
        self.message = message
        self.details = details

    def as_issue(self) -> Issue:
        line = self.details.get("line_number")
        return Issue(
            self.code,
            line if isinstance(line, int) else None,
            self.message,
            details=dict(self.details),
        )
