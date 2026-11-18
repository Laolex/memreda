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


@dataclass(frozen=True, slots=True)
class IssueInfo:
    """Plain-language description of one code, served to the UI (single source of truth)."""

    title: str
    meaning: str
    remedy: str


_I = IssueInfo
ISSUE_INFO: dict[IssueCode, IssueInfo] = {
    # ---- file level: the whole file is unusable
    IssueCode.ENCODING_ERROR: _I(
        "File is not valid text in the declared encoding",
        "A byte in the file cannot be decoded with the encoding chosen in the mapping profile. "
        "The byte offset is reported.",
        "Re-export the file, or create a profile version with the correct encoding.",
    ),
    IssueCode.MALFORMED_CSV: _I(
        "File is not well-formed CSV",
        "A quoted value is not closed, a quote appears in the wrong place, or the file "
        "contains NUL characters (binary data).",
        "Check the export settings of the source system; open the file in a text editor.",
    ),
    IssueCode.HEADER_MISSING: _I(
        "No header row found",
        "The header row declared in the profile is empty or the file ends before it.",
        "Check the profile's header row number.",
    ),
    IssueCode.REQUIRED_COLUMN_MISSING: _I(
        "A mapped column is not in the file",
        "The profile maps a column name that does not occur in the header.",
        "Fix the column names in a new profile version, or export the missing column.",
    ),
    IssueCode.DUPLICATE_HEADER: _I(
        "A mapped column name appears more than once",
        "The mapping cannot tell which of the identically named columns to use.",
        "Rename the duplicate column in the source file.",
    ),
    IssueCode.TOO_MANY_ROWS: _I(
        "File has more data rows than the limit",
        "Synchronous import is limited to a measured number of rows.",
        "Split the file (for example by month) and import the parts separately.",
    ),
    IssueCode.TOO_MANY_COLUMNS: _I(
        "File has too many columns",
        "A line has more columns than the configured limit.",
        "Remove unused columns from the export.",
    ),
    IssueCode.NO_DATA_ROWS: _I(
        "File has no data rows",
        "Only a header (and possibly blank lines) was found.",
        "Check that the export actually contains data for the chosen period.",
    ),
    IssueCode.TOO_MANY_BLANK_LINES: _I(
        "File has too many empty lines",
        "More empty lines than the configured limit; the file is probably not a CSV export.",
        "Remove the empty lines or re-export the file.",
    ),
    # ---- row level errors: the row is rejected, other rows are unaffected
    IssueCode.WRONG_COLUMN_COUNT: _I(
        "Row has a different number of cells than the header",
        "The row cannot be matched to the header columns.",
        "Check for unquoted delimiters inside values.",
    ),
    IssueCode.CELL_TOO_LONG: _I(
        "A cell is longer than the limit",
        "Very long cells are refused.",
        "Shorten or remove the value in the source.",
    ),
    IssueCode.REQUIRED_VALUE_MISSING: _I(
        "A required value is empty",
        "Date, product, quantity and (for receipt lines) line id parts must be present.",
        "Fill in the value in the source, or remove the row.",
    ),
    IssueCode.INVALID_DATE: _I(
        "Date does not match the profile's date format",
        "Dates are parsed only with the declared format; nothing is guessed.",
        "Correct the value, or create a profile version with the right date format.",
    ),
    IssueCode.INVALID_DATETIME: _I(
        "Timestamp does not match the format or is out of range",
        "Timestamps are parsed only with the declared format and must be a real instant.",
        "Correct the value, or create a profile version with the right datetime format.",
    ),
    IssueCode.AMBIGUOUS_LOCAL_TIME: _I(
        "Local time does not exist or occurs twice",
        "The time falls in a daylight-saving gap or repeat in the store's timezone.",
        "Export timestamps with a UTC offset.",
    ),
    IssueCode.INVALID_NUMBER: _I(
        "Value is not a valid number",
        "Only plain numbers in the profile's number format are accepted; exponents, "
        "text and ambiguous separators are refused.",
        "Correct the value, or fix the profile's decimal and thousands separators.",
    ),
    IssueCode.EXCESS_PRECISION: _I(
        "Too many decimal places (nothing is rounded)",
        "Quantities allow 6 decimals, money whole kobo. Values that would need rounding "
        "are refused instead of being changed.",
        "Correct the value at the source.",
    ),
    IssueCode.QUANTITY_OUT_OF_RANGE: _I(
        "Number is too large to store",
        "The value, or the value after unit conversion, exceeds what can be stored exactly.",
        "Check for a misplaced decimal point or a wrong unit.",
    ),
    IssueCode.NEGATIVE_QUANTITY: _I(
        "Negative quantity",
        "Sales and stock quantities cannot be negative. Returns are not supported yet and "
        "are never subtracted from sales.",
        "Remove return rows from the file.",
    ),
    IssueCode.NEGATIVE_REVENUE: _I(
        "Negative revenue", "Revenue cannot be negative.", "Remove refund rows from the file."
    ),
    IssueCode.NEGATIVE_PRICE: _I(
        "Negative unit price", "Unit price cannot be negative.", "Correct the value."
    ),
    IssueCode.NON_INTEGER_DISCRETE_QUANTITY: _I(
        "Fraction of an indivisible product",
        "The product is counted in whole units ('each') but the quantity after conversion "
        "is fractional.",
        "Correct the quantity, or the product's base unit or unit conversion.",
    ),
    IssueCode.UNKNOWN_PRODUCT: _I(
        "Product not found in the catalog",
        "No SKU or alias matches this value. Memreda never guesses a match.",
        "Add the value as an alias of the right product (or add the product), then validate again.",
    ),
    IssueCode.AMBIGUOUS_PRODUCT: _I(
        "Value matches two different products",
        "An alias and a SKU with the same value point to different products.",
        "Remove the ambiguity in the catalog.",
    ),
    IssueCode.UNKNOWN_UNIT: _I(
        "Unit has no conversion for this product",
        "The unit is not the product's base unit and no conversion is defined.",
        "Add a unit conversion to the product, then validate again.",
    ),
    IssueCode.UNSUPPORTED_CURRENCY: _I(
        "Currency is not supported",
        "Only NGN is supported.",
        "Remove rows in other currencies.",
    ),
    IssueCode.FUTURE_DATE: _I(
        "Date or time is in the future",
        "Sales cannot be recorded for dates that have not happened yet.",
        "Check the date format (day and month swapped?) and the store timezone.",
    ),
    IssueCode.DUPLICATE_IDENTITY_IN_FILE: _I(
        "Several rows describe the same thing",
        "Rows share an identity (same product and date, same receipt line, or same product "
        "and count time). All of them are rejected because Memreda will not choose one.",
        "Remove the duplicates, or aggregate them before export.",
    ),
    IssueCode.CONFLICTS_WITH_COMMITTED: _I(
        "Already recorded by another committed batch",
        "A committed batch already holds the same observation. The other batch is named in "
        "the row details.",
        "Withdraw the other batch first if it is wrong, or drop these rows.",
    ),
    IssueCode.GRANULARITY_CONFLICT: _I(
        "Would double count against daily totals or receipt lines",
        "A committed batch holds daily totals for this product and date, and this file has "
        "receipt lines (or the reverse). Adding both would count sales twice.",
        "Keep one kind of data for those dates.",
    ),
    IssueCode.OVERLAPPING_UNIDENTIFIED_LINES: _I(
        "Receipt lines without ids overlap committed lines",
        "Without line ids a repeated sale cannot be told from a duplicate row.",
        "Export a receipt or line id and map it in the profile.",
    ),
    IssueCode.DATE_COVERED_BY_OTHER_BATCH: _I(
        "Date is covered by another batch's completeness claim",
        "Another batch claimed to report all sales for this date.",
        "Withdraw that batch, or drop the rows for this date.",
    ),
    # ---- warnings and information: the row is accepted
    IssueCode.REVENUE_PRICE_MISMATCH: _I(
        "Revenue differs from price times quantity",
        "Could be a discount or a data error. The row is accepted and flagged.",
        "Review if the difference is unexpected.",
    ),
    IssueCode.FORMULA_LIKE_VALUE: _I(
        "Value looks like a spreadsheet formula",
        "Values starting with = + - @ are stored as plain text and never evaluated.",
        "No action; do not open exports of this data in a spreadsheet without care.",
    ),
    IssueCode.WHITESPACE_TRIMMED: _I(
        "Leading or trailing spaces ignored",
        "The original text with its spaces is preserved.",
        "No action needed.",
    ),
    IssueCode.ZERO_QUANTITY_ROW: _I(
        "Explicit zero quantity",
        "The source states zero. This is an observed zero.",
        "No action needed.",
    ),
    IssueCode.ZERO_ON_HAND: _I(
        "Stock count of zero",
        "Evidence of a stockout at that instant. Sales on that day may understate demand.",
        "No action needed.",
    ),
    IssueCode.BLANK_LINE_SKIPPED: _I(
        "Empty lines skipped",
        "Empty lines are not data rows. Consecutive empty lines are reported once.",
        "No action needed.",
    ),
    IssueCode.BLANK_LINES_SUMMARIZED: _I(
        "More empty-line runs than are listed",
        "After 100 runs of empty lines the rest are counted but not listed.",
        "No action needed.",
    ),
}


def issue_level(code: IssueCode) -> str:
    return "file" if code in FILE_LEVEL_CODES else "row"
