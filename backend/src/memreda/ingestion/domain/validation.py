"""Row validation and canonicalization (pure).

``evaluate`` streams the file twice:

1. Parse every row and collect identity keys and the business-date range.
   Needed so that *every* row of a duplicate group is rejected (no row is
   preferred over another), and to know which committed data to compare with.
2. Parse again, classify each row against the in-file keys and the committed
   data (``ActiveIndex``), and hand each outcome to the caller.

Memory is bounded by the number of distinct identity keys, not by row size.
The same inputs always give the same outcomes and the same ``result_sha256``.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from memreda.catalog.api import CatalogSnapshot, ConversionError, fits_quantity, to_base_qty
from memreda.core.decimal import (
    DECIMAL_CONTEXT,
    decimal_str,
    exact_product,
    significant_decimal_places,
)
from memreda.ingestion.domain.csv_reader import (
    BlankLine,
    CsvHeader,
    Limits,
    OpenStream,
    RawRecord,
    read_csv,
)
from memreda.ingestion.domain.fields import (
    is_formula_like,
    localize,
    parse_date,
    parse_datetime,
    parse_decimal,
    to_minor_units,
)
from memreda.ingestion.domain.issues import (
    FileLevelError,
    Issue,
    IssueCode,
    Severity,
)
from memreda.ingestion.domain.profile import CanonicalField, DatasetKind, MappingProfileSpec

MAX_BLANK_RUN_ISSUES = 100


def canonical_json(values: list[Any]) -> str:
    """Unambiguous text for a list of scalars (strings are escaped, so no value can
    imitate a separator). Used for line ids and for the hashed candidate encoding."""
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def encode_line_id(parts: list[str]) -> str:
    """Composite receipt-line id as a JSON array of its (trimmed) parts.

    Joining with a delimiter is ambiguous for any delimiter that can occur in a cell
    (``("a|b", "c")`` and ``("a", "b|c")`` would collide). A JSON array is injective.
    """
    return canonical_json(list(parts))


MAX_SOURCE_DECIMALS = 6

Granularity = Literal["daily", "line"]


class _InternalError(RuntimeError):
    """An internal invariant of the pipeline was broken (a bug, not bad input)."""


# ---------------------------------------------------------------- candidates


@dataclass(frozen=True, slots=True)
class SalesCandidate:
    line_number: int
    product_id: UUID
    business_date: date
    granularity: Granularity
    sold_at: datetime | None
    line_id: str | None
    source_quantity: Decimal
    source_unit: str | None
    quantity_base_qty: Decimal
    revenue_minor: int | None
    unit_price_minor: int | None
    currency: str

    def canonical(self) -> str:
        """Injective text form hashed into ``result_sha256`` (format version 1)."""
        return canonical_json(
            [
                "sales",
                self.line_number,
                str(self.product_id),
                self.business_date.isoformat(),
                self.granularity,
                self.sold_at.isoformat() if self.sold_at else None,
                self.line_id,
                decimal_str(self.source_quantity),
                self.source_unit,
                decimal_str(self.quantity_base_qty),
                self.revenue_minor,
                self.unit_price_minor,
                self.currency,
            ]
        )


@dataclass(frozen=True, slots=True)
class InventoryCandidate:
    line_number: int
    product_id: UUID
    observed_at: datetime
    business_date: date
    source_quantity: Decimal
    source_unit: str | None
    on_hand_base_qty: Decimal

    def canonical(self) -> str:
        """Injective text form hashed into ``result_sha256`` (format version 1)."""
        return canonical_json(
            [
                "inventory",
                self.line_number,
                str(self.product_id),
                self.observed_at.isoformat(),
                self.business_date.isoformat(),
                decimal_str(self.source_quantity),
                self.source_unit,
                decimal_str(self.on_hand_base_qty),
            ]
        )


Candidate = SalesCandidate | InventoryCandidate
IdentityKey = tuple[Any, ...]


def identity_key(candidate: Candidate) -> IdentityKey | None:
    """The key two rows must not share. Lines without a line id have none."""
    if isinstance(candidate, InventoryCandidate):
        return ("inventory", candidate.product_id, candidate.observed_at)
    if candidate.granularity == "daily":
        return ("daily", candidate.product_id, candidate.business_date)
    if candidate.line_id is not None:
        return ("line", candidate.business_date, candidate.line_id)
    return None


@dataclass(slots=True)
class ParsedRow:
    record: RawRecord
    issues: list[Issue]
    candidate: Candidate | None
    business_date: date | None

    @property
    def rejected(self) -> bool:
        return self.candidate is None


@dataclass(frozen=True, slots=True)
class RowOutcome:
    record: RawRecord
    issues: tuple[Issue, ...]
    candidate: Candidate | None  # None means rejected
    business_date: date | None

    @property
    def accepted(self) -> bool:
        return self.candidate is not None


# ---------------------------------------------------------------- committed data


@dataclass(frozen=True, slots=True)
class ActiveIndex:
    """Active observations of *other* batches for the store, in the date range."""

    daily: dict[tuple[UUID, date], UUID] = field(default_factory=dict)
    line_product_dates: dict[tuple[UUID, date], UUID] = field(default_factory=dict)
    line_ids: dict[tuple[date, str], UUID] = field(default_factory=dict)
    unidentified_line_dates: dict[date, UUID] = field(default_factory=dict)
    identified_line_dates: dict[date, UUID] = field(default_factory=dict)
    inventory: dict[tuple[UUID, datetime], UUID] = field(default_factory=dict)
    covered_dates: dict[date, UUID] = field(default_factory=dict)


LoadActive = Callable[[date | None, date | None], ActiveIndex]


# ---------------------------------------------------------------- column plan


@dataclass(frozen=True, slots=True)
class ColumnPlan:
    columns: dict[CanonicalField, int]
    line_id: tuple[int, ...]
    width: int

    @staticmethod
    def build(spec: MappingProfileSpec, header: CsvHeader) -> ColumnPlan:
        ci = spec.file.header_case_insensitive
        columns: dict[CanonicalField, int] = {}
        names: list[tuple[CanonicalField | None, str]] = [
            (f, ref.source_column) for f, ref in spec.columns.items() if ref.source_column
        ]
        names += [(None, c) for c in spec.line_id_columns]
        line_id: list[int] = []
        missing: list[str] = []
        for canonical, name in names:
            found = header.index_of(name, case_insensitive=ci)
            if not found:
                missing.append(name)
                continue
            if len(found) > 1:
                raise FileLevelError(
                    IssueCode.DUPLICATE_HEADER,
                    f"Header {name!r} appears {len(found)} times; the mapping is ambiguous",
                    line_number=header.line_number,
                    column=name,
                )
            if canonical is None:
                line_id.append(found[0])
            else:
                columns[canonical] = found[0]
        if missing:
            raise FileLevelError(
                IssueCode.REQUIRED_COLUMN_MISSING,
                f"Mapped columns not found in header: {missing}",
                line_number=header.line_number,
                columns=missing,
            )
        return ColumnPlan(columns, tuple(line_id), len(header.names))


# ---------------------------------------------------------------- row parser


class RowParser:
    def __init__(
        self,
        spec: MappingProfileSpec,
        plan: ColumnPlan,
        header: CsvHeader,
        catalog: CatalogSnapshot,
        store_tz: ZoneInfo,
        now: datetime,
        limits: Limits,
    ) -> None:
        self.spec = spec
        self.plan = plan
        self.header = header
        self.catalog = catalog
        self.tz = store_tz
        self.now = now
        self.today = now.astimezone(store_tz).date()
        self.limits = limits

    def parse(self, record: RawRecord) -> ParsedRow:
        issues: list[Issue] = []
        line = record.line_number
        cells = record.cells
        if len(cells) != self.plan.width:
            issues.append(
                Issue(
                    IssueCode.WRONG_COLUMN_COUNT,
                    line,
                    f"Expected {self.plan.width} columns, found {len(cells)}",
                    details={"expected": self.plan.width, "found": len(cells)},
                )
            )
            return ParsedRow(record, issues, None, None)
        for index, cell in enumerate(cells):
            if len(cell) > self.limits.max_cell_chars:
                issues.append(
                    Issue(
                        IssueCode.CELL_TOO_LONG,
                        line,
                        f"Cell longer than {self.limits.max_cell_chars} characters",
                        column=self.header.names[index],
                    )
                )
        if issues:
            return ParsedRow(record, issues, None, None)

        state = _RowState(self, record, issues)
        candidate = state.build()
        failed = any(i.severity is Severity.ERROR for i in issues)
        return ParsedRow(record, issues, None if failed else candidate, state.business_date)


class _RowState:
    """Per-row parsing state. Collects every problem; never stops at the first."""

    def __init__(self, parser: RowParser, record: RawRecord, issues: list[Issue]) -> None:
        self.p = parser
        self.record = record
        self.issues = issues
        self.business_date: date | None = None
        self.trimmed: list[str] = []

    # ------------------------------------------------------------ helpers
    def _add(
        self,
        code: IssueCode,
        message: str,
        column: str | None = None,
        raw: str | None = None,
        **details: Any,
    ) -> None:
        self.issues.append(
            Issue(code, self.record.line_number, message, column, raw, dict(details))
        )

    def _column_name(self, f: CanonicalField) -> str:
        return self.p.header.names[self.p.plan.columns[f]]

    def raw(self, f: CanonicalField) -> tuple[str | None, str | None]:
        """(column name, raw cell) for a mapped column; (None, constant) for a constant."""
        if f in self.p.plan.columns:
            return self._column_name(f), self.record.cells[self.p.plan.columns[f]]
        return None, self.p.spec.constant(f)

    def text(self, f: CanonicalField, *, required: bool) -> tuple[str | None, str | None, str]:
        column, raw = self.raw(f)
        value = (raw or "").strip()
        if raw is not None and column is not None and value != raw:
            self.trimmed.append(column)
        if required and not value:
            self._add(IssueCode.REQUIRED_VALUE_MISSING, f"{f} is empty", column, raw)
        return column, raw, value

    def number(self, f: CanonicalField, *, required: bool) -> Decimal | None:
        column, raw, value = self.text(f, required=required)
        if not value:
            return None
        parsed = parse_decimal(value, self.p.spec.number)
        if isinstance(parsed, IssueCode):
            self._add(parsed, f"{f} is not a valid number", column, raw)
            if raw is not None and is_formula_like(raw):
                self._add(
                    IssueCode.FORMULA_LIKE_VALUE, "Formula-like text stored as text", column, raw
                )
            return None
        return parsed

    # ------------------------------------------------------------ build
    def build(self) -> Candidate | None:
        spec = self.p.spec
        kind = spec.dataset_kind
        product_id = self._product()
        when = self._when(kind)
        if kind is DatasetKind.INVENTORY_SNAPSHOT:
            qty_field = CanonicalField.ON_HAND_QUANTITY
        else:
            qty_field = CanonicalField.QUANTITY
        quantity = self._quantity(qty_field)
        unit_column, _, unit_text = self.text(CanonicalField.UNIT, required=False)
        unit = unit_text or None
        if unit is not None and unit_column is not None and is_formula_like(unit):
            self._add(
                IssueCode.FORMULA_LIKE_VALUE, "Formula-like text stored as text", unit_column, unit
            )

        revenue_minor = price_minor = None
        line_id: str | None = None
        if kind.is_sales:
            self._currency()
            revenue_minor = self._money(CanonicalField.REVENUE, IssueCode.NEGATIVE_REVENUE)
            price_minor = self._money(CanonicalField.UNIT_PRICE, IssueCode.NEGATIVE_PRICE)
            line_id = self._line_id()

        base_qty: Decimal | None = None
        if product_id is not None and quantity is not None:
            product = self.p.catalog.products[product_id]
            converted = to_base_qty(
                quantity, unit, base_unit=product.base_unit, conversions=dict(product.conversions)
            )
            if isinstance(converted, ConversionError):
                code = IssueCode(converted.value)
                self._add(
                    code,
                    _CONVERSION_MESSAGES[converted],
                    unit_column,
                    unit,
                    base_unit=product.base_unit.value,
                )
            else:
                base_qty = converted
                if base_qty == 0:
                    self._add(
                        IssueCode.ZERO_ON_HAND
                        if kind is DatasetKind.INVENTORY_SNAPSHOT
                        else IssueCode.ZERO_QUANTITY_ROW,
                        "Explicit zero quantity in source",
                    )

        if revenue_minor is not None and price_minor is not None and quantity is not None:
            # Exact: a 19-digit price times a 24-digit quantity needs 43 digits.
            expected = exact_product(Decimal(price_minor), quantity)
            if expected is None or expected != revenue_minor:
                self._add(
                    IssueCode.REVENUE_PRICE_MISMATCH,
                    "Revenue differs from unit price x quantity (discount or data error)",
                    expected_minor=decimal_str(expected) if expected is not None else None,
                    revenue_minor=revenue_minor,
                )

        if self.trimmed:
            self._add(
                IssueCode.WHITESPACE_TRIMMED,
                "Leading/trailing whitespace ignored",
                columns=self.trimmed,
            )

        if any(i.severity is Severity.ERROR for i in self.issues):
            return None
        if product_id is None:
            raise _InternalError("product_id is not None")
        if quantity is None:
            raise _InternalError("quantity is not None")
        if base_qty is None:
            raise _InternalError("base_qty is not None")
        if self.business_date is None:
            raise _InternalError("self.business_date is not None")
        if kind is DatasetKind.INVENTORY_SNAPSHOT:
            if not isinstance(when, datetime):
                raise _InternalError("isinstance(when, datetime)")
            return InventoryCandidate(
                self.record.line_number,
                product_id,
                when,
                self.business_date,
                quantity,
                unit,
                base_qty,
            )
        return SalesCandidate(
            line_number=self.record.line_number,
            product_id=product_id,
            business_date=self.business_date,
            granularity="daily" if kind is DatasetKind.SALES_DAILY else "line",
            sold_at=when if isinstance(when, datetime) else None,
            line_id=line_id,
            source_quantity=quantity,
            source_unit=unit,
            quantity_base_qty=base_qty,
            revenue_minor=revenue_minor,
            unit_price_minor=price_minor,
            currency=spec.currency,
        )

    def _product(self) -> UUID | None:
        column, raw, value = self.text(CanonicalField.PRODUCT_REF, required=True)
        if not value:
            return None
        if is_formula_like(value):
            self._add(IssueCode.FORMULA_LIKE_VALUE, "Formula-like text stored as text", column, raw)
        match = self.p.spec.product_match
        resolution = self.p.catalog.resolve(match.source_system, match.by, value)
        if resolution.ambiguous:
            self._add(
                IssueCode.AMBIGUOUS_PRODUCT,
                "Alias and SKU resolve to different products",
                column,
                raw,
            )
            return None
        if resolution.product_id is None:
            self._add(IssueCode.UNKNOWN_PRODUCT, "No product matches this value", column, raw)
        return resolution.product_id

    def _when(self, kind: DatasetKind) -> date | datetime | None:
        spec = self.p.spec
        if CanonicalField.BUSINESS_DATE in spec.columns:
            column, raw, value = self.text(CanonicalField.BUSINESS_DATE, required=True)
            if not value:
                return None
            if spec.date_format is None:
                raise _InternalError("spec.date_format is not None")
            parsed = parse_date(value, spec.date_format)
            if isinstance(parsed, IssueCode):
                self._add(parsed, f"Date does not match format {spec.date_format!r}", column, raw)
                return None
            self.business_date = parsed
            if parsed > self.p.today:
                self._add(IssueCode.FUTURE_DATE, "Business date is in the future", column, raw)
            if kind is DatasetKind.INVENTORY_SNAPSHOT:
                if spec.snapshot_time_of_day is None:
                    raise _InternalError("spec.snapshot_time_of_day is not None")
                local = localize(datetime.combine(parsed, spec.snapshot_time_of_day), self.p.tz)
                if isinstance(local, IssueCode):
                    self._add(
                        local,
                        "Snapshot time does not exist, is ambiguous, or is out of range locally",
                        column,
                        raw,
                    )
                    return None
                return local.astimezone(UTC)
            return parsed
        f = (
            CanonicalField.SOLD_AT
            if kind is DatasetKind.SALES_LINES
            else CanonicalField.OBSERVED_AT
        )
        column, raw, value = self.text(f, required=True)
        if not value:
            return None
        if spec.datetime_format is None:
            raise _InternalError("spec.datetime_format is not None")
        instant = parse_datetime(value, spec.datetime_format, self.p.tz)
        if isinstance(instant, IssueCode):
            self._add(
                instant,
                f"Datetime does not match {spec.datetime_format!r} or is "
                "ambiguous in the store timezone",
                column,
                raw,
            )
            return None
        try:
            self.business_date = instant.astimezone(self.p.tz).date()
        except OverflowError:  # the local date would be outside year 1..9999
            self._add(IssueCode.INVALID_DATETIME, "Timestamp is out of range", column, raw)
            return None
        if instant > self.p.now:
            self._add(IssueCode.FUTURE_DATE, "Timestamp is in the future", column, raw)
        return instant

    def _quantity(self, f: CanonicalField) -> Decimal | None:
        value = self.number(f, required=True)
        if value is None:
            return None
        column, raw = self.raw(f)
        if value < 0:
            self._add(
                IssueCode.NEGATIVE_QUANTITY,
                "Negative quantities are not sales or stock (returns are out of scope)",
                column,
                raw,
            )
            return None
        if significant_decimal_places(value) > MAX_SOURCE_DECIMALS:
            self._add(IssueCode.EXCESS_PRECISION, "More than 6 decimal places", column, raw)
            return None
        if not fits_quantity(value):
            # The source value is stored too (numeric(24, 6)); refuse rather than overflow.
            self._add(IssueCode.QUANTITY_OUT_OF_RANGE, "Quantity is too large", column, raw)
            return None
        return value

    def _money(self, f: CanonicalField, negative: IssueCode) -> int | None:
        if f not in self.p.spec.columns:
            return None
        value = self.number(f, required=False)
        if value is None:
            return None
        column, raw = self.raw(f)
        if value < 0:
            self._add(negative, f"{f} cannot be negative", column, raw)
            return None
        minor = to_minor_units(value)
        if isinstance(minor, IssueCode):
            self._add(minor, f"{f} has fractions of a kobo or is too large", column, raw)
            return None
        return minor

    def _currency(self) -> None:
        if CanonicalField.CURRENCY not in self.p.spec.columns:
            return
        column, raw, value = self.text(CanonicalField.CURRENCY, required=False)
        if value and value.upper() != self.p.spec.currency:
            self._add(
                IssueCode.UNSUPPORTED_CURRENCY,
                f"Only {self.p.spec.currency} is supported",
                column,
                raw,
            )

    def _line_id(self) -> str | None:
        if not self.p.plan.line_id:
            return None
        parts: list[str] = []
        for index in self.p.plan.line_id:
            raw = self.record.cells[index]
            value = raw.strip()
            if not value:
                self._add(
                    IssueCode.REQUIRED_VALUE_MISSING,
                    "Line id part is empty",
                    self.p.header.names[index],
                    raw,
                )
                return None
            parts.append(value)
        return encode_line_id(parts)


_CONVERSION_MESSAGES = {
    ConversionError.UNKNOWN_UNIT: "No conversion to the product's base unit is defined",
    ConversionError.EXCESS_PRECISION: "Converted quantity needs more than 6 decimal places",
    ConversionError.NON_INTEGER_DISCRETE: "Product is sold in whole units; quantity is fractional",
    ConversionError.OUT_OF_RANGE: "Converted quantity is too large",
}


# ---------------------------------------------------------------- classification


@dataclass(slots=True)
class KeyScan:
    counts: Counter[IdentityKey] = field(default_factory=Counter)
    min_date: date | None = None
    max_date: date | None = None

    def add(self, parsed: ParsedRow) -> None:
        if parsed.business_date is not None:
            d = parsed.business_date
            self.min_date = d if self.min_date is None or d < self.min_date else self.min_date
            self.max_date = d if self.max_date is None or d > self.max_date else self.max_date
        if parsed.candidate is not None:
            key = identity_key(parsed.candidate)
            if key is not None:
                self.counts[key] += 1

    @property
    def duplicate_groups(self) -> int:
        return sum(1 for n in self.counts.values() if n > 1)


def classify(parsed: ParsedRow, scan: KeyScan, active: ActiveIndex) -> RowOutcome:
    """Apply in-file duplicate and committed-data conflict rules to one parsed row."""
    issues = list(parsed.issues)
    candidate = parsed.candidate
    if candidate is None:
        return RowOutcome(parsed.record, tuple(issues), None, parsed.business_date)
    line = parsed.record.line_number

    def reject(code: IssueCode, message: str, batch: UUID | None = None) -> None:
        details = {"conflicting_batch_id": str(batch)} if batch else {}
        issues.append(Issue(code, line, message, details=details))

    key = identity_key(candidate)
    if key is not None and scan.counts[key] > 1:
        reject(
            IssueCode.DUPLICATE_IDENTITY_IN_FILE,
            f"{scan.counts[key]} rows share this identity; none is chosen over the others",
        )

    if isinstance(candidate, InventoryCandidate):
        other = active.inventory.get((candidate.product_id, candidate.observed_at))
        if other:
            reject(
                IssueCode.CONFLICTS_WITH_COMMITTED,
                "A committed snapshot exists for this product and instant",
                other,
            )
    else:
        pd = (candidate.product_id, candidate.business_date)
        d = candidate.business_date
        if candidate.granularity == "daily":
            if other := active.daily.get(pd):
                reject(
                    IssueCode.CONFLICTS_WITH_COMMITTED,
                    "A committed daily total exists for this product and date",
                    other,
                )
            if other := active.line_product_dates.get(pd):
                reject(
                    IssueCode.GRANULARITY_CONFLICT,
                    "Committed receipt lines exist for this product and date; "
                    "adding a daily total would double count",
                    other,
                )
        else:
            if other := active.daily.get(pd):
                reject(
                    IssueCode.GRANULARITY_CONFLICT,
                    "A committed daily total exists for this product and date; "
                    "adding receipt lines would double count",
                    other,
                )
            if candidate.line_id is not None:
                if other := active.line_ids.get((d, candidate.line_id)):
                    reject(
                        IssueCode.CONFLICTS_WITH_COMMITTED,
                        "A committed line with this line id exists",
                        other,
                    )
                if other := active.unidentified_line_dates.get(d):
                    reject(
                        IssueCode.OVERLAPPING_UNIDENTIFIED_LINES,
                        "Committed lines without line ids exist on this date; "
                        "duplicates cannot be told apart from repeat sales",
                        other,
                    )
            elif other := (
                active.unidentified_line_dates.get(d) or active.identified_line_dates.get(d)
            ):
                reject(
                    IssueCode.OVERLAPPING_UNIDENTIFIED_LINES,
                    "Committed lines exist on this date and this file has no line ids; "
                    "duplicates cannot be told apart from repeat sales",
                    other,
                )
        if other := active.covered_dates.get(d):
            reject(
                IssueCode.DATE_COVERED_BY_OTHER_BATCH,
                "Another batch claims complete coverage of this date",
                other,
            )

    rejected = any(i.severity is Severity.ERROR for i in issues)
    return RowOutcome(
        parsed.record, tuple(issues), None if rejected else candidate, parsed.business_date
    )


# ---------------------------------------------------------------- quality profile


@dataclass(slots=True)
class QualityProfileBuilder:
    """Data-quality profile of one validation run. Counts only; no estimates."""

    kind: DatasetKind
    rows_total: int = 0
    rows_accepted: int = 0
    rows_rejected: int = 0
    rows_with_warnings: int = 0
    blank_lines: int = 0
    blank_line_runs: int = 0
    issues_by_code: Counter[str] = field(default_factory=Counter)
    rejected_dates: set[date] = field(default_factory=set)
    rejected_without_date: int = 0
    accepted_dates: set[date] = field(default_factory=set)
    products: set[UUID] = field(default_factory=set)
    zero_quantity_rows: int = 0
    quantity_base_total: Decimal = Decimal(0)
    revenue_minor_total: int = 0
    rows_with_revenue: int = 0
    duplicate_groups: int = 0
    _hash: Any = field(default_factory=hashlib.sha256)

    def add(self, outcome: RowOutcome) -> None:
        self.rows_total += 1
        for issue in outcome.issues:
            self.issues_by_code[issue.code.value] += 1
        c = outcome.candidate
        if c is None:
            self.rows_rejected += 1
            if outcome.business_date is None:
                self.rejected_without_date += 1
            else:
                self.rejected_dates.add(outcome.business_date)
            return
        self.rows_accepted += 1
        if any(i.severity is Severity.WARNING for i in outcome.issues):
            self.rows_with_warnings += 1
        self.accepted_dates.add(c.business_date)
        self.products.add(c.product_id)
        qty = c.on_hand_base_qty if isinstance(c, InventoryCandidate) else c.quantity_base_qty
        with localcontext(DECIMAL_CONTEXT):
            self.quantity_base_total += qty
        if qty == 0:
            self.zero_quantity_rows += 1
        if isinstance(c, SalesCandidate) and c.revenue_minor is not None:
            self.revenue_minor_total += c.revenue_minor
            self.rows_with_revenue += 1
        self._hash.update(c.canonical().encode("utf-8") + b"\n")

    def count_issue(self, issue: Issue) -> None:
        self.issues_by_code[issue.code.value] += 1

    @property
    def result_sha256(self) -> str:
        return str(self._hash.hexdigest())

    def to_json(self) -> dict[str, Any]:
        accepted = sorted(self.accepted_dates)
        return {
            "dataset_kind": self.kind.value,
            "rows_total": self.rows_total,
            "rows_accepted": self.rows_accepted,
            "rows_rejected": self.rows_rejected,
            "rows_with_warnings": self.rows_with_warnings,
            "blank_lines_skipped": self.blank_lines,
            "blank_line_runs": self.blank_line_runs,
            "issues_by_code": dict(sorted(self.issues_by_code.items())),
            "duplicate_key_groups": self.duplicate_groups,
            "business_date_min": accepted[0].isoformat() if accepted else None,
            "business_date_max": accepted[-1].isoformat() if accepted else None,
            "dates_with_accepted_rows": len(accepted),
            "dates_with_rejected_rows": [d.isoformat() for d in sorted(self.rejected_dates)],
            "rejected_rows_without_date": self.rejected_without_date,
            "distinct_products": len(self.products),
            "zero_quantity_rows": self.zero_quantity_rows,
            "quantity_base_total": decimal_str(self.quantity_base_total),
            "revenue_minor_total": self.revenue_minor_total,
            "rows_with_revenue": self.rows_with_revenue,
            "value_kind": "observed",
        }


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    header: CsvHeader
    profile: QualityProfileBuilder

    @property
    def result_sha256(self) -> str:
        return self.profile.result_sha256


class _BlankRuns:
    """Collapses consecutive blank lines into runs, itemizing at most ``MAX_BLANK_RUN_ISSUES``.

    Memory and issue volume stay bounded however many blank lines a file has: one
    open run, one counter pair, and at most ``MAX_BLANK_RUN_ISSUES + 1`` emitted
    issues. The exact totals are kept in the quality profile.
    """

    def __init__(self, profile: QualityProfileBuilder, emit: Callable[[Issue], None]) -> None:
        self._profile = profile
        self._emit = emit
        self._start: int | None = None
        self._end = 0
        self._itemized = 0
        self._summarized_runs = 0
        self._summarized_lines = 0

    def add(self, line_number: int) -> None:
        self._profile.blank_lines += 1
        if self._start is not None and line_number == self._end + 1:
            self._end = line_number
            return
        self.close()
        self._start = self._end = line_number

    def close(self) -> None:
        if self._start is None:
            return
        count = self._end - self._start + 1
        self._profile.blank_line_runs += 1
        if self._itemized < MAX_BLANK_RUN_ISSUES:
            self._itemized += 1
            self._issue(
                Issue(
                    IssueCode.BLANK_LINE_SKIPPED,
                    self._start,
                    "Empty line(s) skipped; they are not data rows"
                    if count > 1
                    else "Empty line skipped; it is not a data row",
                    details={"first_line": self._start, "last_line": self._end, "count": count},
                )
            )
        else:
            self._summarized_runs += 1
            self._summarized_lines += count
        self._start = None

    def finish(self) -> None:
        self.close()
        if self._summarized_runs:
            self._issue(
                Issue(
                    IssueCode.BLANK_LINES_SUMMARIZED,
                    None,
                    "Further runs of empty lines were skipped and are not itemized",
                    details={"runs": self._summarized_runs, "lines": self._summarized_lines},
                )
            )

    def _issue(self, issue: Issue) -> None:
        self._profile.count_issue(issue)
        self._emit(issue)


def _records(
    open_stream: OpenStream, spec: MappingProfileSpec, limits: Limits
) -> Iterator[CsvHeader | RawRecord | BlankLine]:
    return read_csv(open_stream, spec.file, limits)


def evaluate(
    *,
    open_stream: OpenStream,
    spec: MappingProfileSpec,
    catalog: CatalogSnapshot,
    store_tz: ZoneInfo,
    now: datetime,
    limits: Limits,
    load_active: LoadActive,
    on_row: Callable[[RowOutcome], None],
    on_blank: Callable[[Issue], None],
) -> EvaluationResult:
    """Validate a whole file. Raises ``FileLevelError`` if the file is unusable."""
    parser: RowParser | None = None
    header: CsvHeader | None = None
    scan = KeyScan()
    for item in _records(open_stream, spec, limits):
        if isinstance(item, CsvHeader):
            header = item
            parser = RowParser(
                spec, ColumnPlan.build(spec, item), item, catalog, store_tz, now, limits
            )
        elif isinstance(item, RawRecord):
            if parser is None:
                raise _InternalError("parser is not None")
            scan.add(parser.parse(item))
    if parser is None:
        raise _InternalError("parser is not None")
    if header is None:
        raise _InternalError("header is not None")

    active = load_active(scan.min_date, scan.max_date)
    profile = QualityProfileBuilder(spec.dataset_kind, duplicate_groups=scan.duplicate_groups)
    blanks = _BlankRuns(profile, on_blank)
    for item in _records(open_stream, spec, limits):
        if isinstance(item, RawRecord):
            blanks.close()
            outcome = classify(parser.parse(item), scan, active)
            profile.add(outcome)
            on_row(outcome)
        elif isinstance(item, BlankLine):
            blanks.add(item.line_number)
    blanks.finish()
    return EvaluationResult(header, profile)


def iter_candidates(outcomes: Iterable[RowOutcome]) -> Iterator[Candidate]:
    for outcome in outcomes:
        if outcome.candidate is not None:
            yield outcome.candidate
