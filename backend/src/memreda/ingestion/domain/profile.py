"""Mapping profiles: an explicit, versioned description of one source format.

Nothing about a file is inferred at import time. Every format property
(encoding, delimiter, date format, number format, units, currency) is declared
here, and the spec is immutable once stored.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import time
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from memreda.catalog.api import AliasKind


class DatasetKind(StrEnum):
    SALES_DAILY = "sales_daily"
    SALES_LINES = "sales_lines"
    INVENTORY_SNAPSHOT = "inventory_snapshot"

    @property
    def is_sales(self) -> bool:
        return self is not DatasetKind.INVENTORY_SNAPSHOT


class CanonicalField(StrEnum):
    BUSINESS_DATE = "business_date"
    SOLD_AT = "sold_at"
    OBSERVED_AT = "observed_at"
    PRODUCT_REF = "product_ref"
    QUANTITY = "quantity"
    ON_HAND_QUANTITY = "on_hand_quantity"
    UNIT = "unit"
    REVENUE = "revenue"
    UNIT_PRICE = "unit_price"
    CURRENCY = "currency"


_SALES_OPTIONAL = {
    CanonicalField.UNIT,
    CanonicalField.REVENUE,
    CanonicalField.UNIT_PRICE,
    CanonicalField.CURRENCY,
}
REQUIRED_FIELDS: dict[DatasetKind, set[CanonicalField]] = {
    DatasetKind.SALES_DAILY: {
        CanonicalField.BUSINESS_DATE,
        CanonicalField.PRODUCT_REF,
        CanonicalField.QUANTITY,
    },
    DatasetKind.SALES_LINES: {
        CanonicalField.SOLD_AT,
        CanonicalField.PRODUCT_REF,
        CanonicalField.QUANTITY,
    },
    DatasetKind.INVENTORY_SNAPSHOT: {CanonicalField.PRODUCT_REF, CanonicalField.ON_HAND_QUANTITY},
}
OPTIONAL_FIELDS: dict[DatasetKind, set[CanonicalField]] = {
    DatasetKind.SALES_DAILY: _SALES_OPTIONAL,
    DatasetKind.SALES_LINES: _SALES_OPTIONAL,
    DatasetKind.INVENTORY_SNAPSHOT: {
        CanonicalField.UNIT,
        CanonicalField.OBSERVED_AT,
        CanonicalField.BUSINESS_DATE,
    },
}
CONSTANT_ALLOWED = {CanonicalField.UNIT, CanonicalField.CURRENCY}

_DIRECTIVE = re.compile(r"%(.)")
_DATE_DIRECTIVES = {"Y", "y", "m", "d", "b", "B", "%"}
_TIME_DIRECTIVES = {"H", "I", "p", "M", "S", "f", "z"}


def _check_format(fmt: str, *, with_time: bool) -> None:
    directives = _DIRECTIVE.findall(fmt)
    allowed = _DATE_DIRECTIVES | (_TIME_DIRECTIVES if with_time else set())
    unknown = set(directives) - allowed
    if unknown:
        raise ValueError(f"unsupported directives: {sorted('%' + d for d in unknown)}")
    present = set(directives)
    if not present & {"Y", "y"} or not present & {"m", "b", "B"} or "d" not in present:
        raise ValueError("format must contain a year (%Y or %y), a month and a day (%d)")
    if with_time:
        if not present & {"H", "I"} or "M" not in present:
            raise ValueError("datetime format must contain an hour and minutes")
        if ("I" in present) != ("p" in present):
            raise ValueError("%I requires %p (and %p requires %I)")
    for directive in present - {"%"}:
        if directives.count(directive) > 1:
            raise ValueError(f"directive %{directive} appears more than once")


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FileFormat(_Frozen):
    format: Literal["csv"] = "csv"
    encoding: Literal["utf-8", "utf-8-sig", "cp1252"]
    delimiter: str = Field(min_length=1, max_length=1)
    quotechar: str = Field(default='"', min_length=1, max_length=1)
    header_row: PositiveInt = Field(default=1, le=100)
    header_case_insensitive: bool = False

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if self.delimiter == self.quotechar:
            raise ValueError("delimiter and quotechar must differ")
        if self.delimiter in "\r\n" or self.quotechar in "\r\n":
            raise ValueError("delimiter and quotechar cannot be line breaks")
        return self


class NumberFormat(_Frozen):
    decimal_separator: Literal[".", ","] = "."
    thousands_separator: Literal[",", ".", " ", ""] = ""
    strip_tokens: tuple[str, ...] = Field(default=(), max_length=5)

    @model_validator(mode="after")
    def _separators(self) -> Self:
        if self.decimal_separator == self.thousands_separator:
            raise ValueError("decimal and thousands separators must differ")
        for token in self.strip_tokens:
            if not 1 <= len(token) <= 8 or any(c.isdigit() or c in ".,+-" for c in token):
                raise ValueError("strip tokens are 1-8 chars with no digits, signs or separators")
        return self


class ColumnRef(_Frozen):
    source_column: str | None = Field(default=None, min_length=1, max_length=200)
    constant: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.source_column is None) == (self.constant is None):
            raise ValueError("exactly one of source_column or constant is required")
        return self


class ProductMatch(_Frozen):
    by: AliasKind
    source_system: str = Field(min_length=1, max_length=64)


class MappingProfileSpec(_Frozen):
    dataset_kind: DatasetKind
    file: FileFormat
    columns: dict[CanonicalField, ColumnRef]
    line_id_columns: tuple[str, ...] = Field(default=(), max_length=5)
    date_format: str | None = Field(default=None, max_length=40)
    datetime_format: str | None = Field(default=None, max_length=60)
    snapshot_time_of_day: time | None = None
    number: NumberFormat = NumberFormat()
    product_match: ProductMatch
    currency: Literal["NGN"] = "NGN"

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        kind = self.dataset_kind
        mapped = set(self.columns)
        missing = REQUIRED_FIELDS[kind] - mapped
        if missing:
            raise ValueError(f"required_field_unmapped: {sorted(missing)}")
        unknown = mapped - REQUIRED_FIELDS[kind] - OPTIONAL_FIELDS[kind]
        if unknown:
            raise ValueError(f"invalid_mapping: fields not allowed for {kind}: {sorted(unknown)}")
        for name, ref in self.columns.items():
            if ref.constant is not None and name not in CONSTANT_ALLOWED:
                raise ValueError(f"invalid_mapping: {name} cannot be a constant")
        sources = [ref.source_column for ref in self.columns.values() if ref.source_column]
        if len(sources) != len(set(sources)):
            raise ValueError("invalid_mapping: one source column is mapped to two fields")

        if kind is DatasetKind.INVENTORY_SNAPSHOT:
            has_instant = CanonicalField.OBSERVED_AT in mapped
            has_date = CanonicalField.BUSINESS_DATE in mapped
            if has_instant == has_date:
                raise ValueError("inventory maps exactly one of observed_at or business_date")
            if has_date and self.snapshot_time_of_day is None:
                raise ValueError("snapshot_time_of_day is required with a date-only snapshot")
            if has_instant and self.snapshot_time_of_day is not None:
                raise ValueError("snapshot_time_of_day is only for date-only snapshots")
        elif self.snapshot_time_of_day is not None:
            raise ValueError("snapshot_time_of_day is only for inventory snapshots")

        if self.line_id_columns:
            if kind is not DatasetKind.SALES_LINES:
                raise ValueError("line_id_columns are only for sales_lines")
            if len(set(self.line_id_columns)) != len(self.line_id_columns) or any(
                not c for c in self.line_id_columns
            ):
                raise ValueError("line_id_columns must be distinct and non-empty")

        needs_date = CanonicalField.BUSINESS_DATE in mapped
        needs_datetime = bool(mapped & {CanonicalField.SOLD_AT, CanonicalField.OBSERVED_AT})
        if needs_date != (self.date_format is not None):
            raise ValueError("invalid_date_format: date_format is required iff business_date")
        if needs_datetime != (self.datetime_format is not None):
            raise ValueError("invalid_date_format: datetime_format is required iff a datetime")
        try:
            if self.date_format is not None:
                _check_format(self.date_format, with_time=False)
            if self.datetime_format is not None:
                _check_format(self.datetime_format, with_time=True)
        except ValueError as exc:
            raise ValueError(f"invalid_date_format: {exc}") from None
        return self

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def source_column(self, name: CanonicalField) -> str | None:
        ref = self.columns.get(name)
        return ref.source_column if ref is not None else None

    def constant(self, name: CanonicalField) -> str | None:
        ref = self.columns.get(name)
        return ref.constant if ref is not None else None


def parse_profile(raw: dict[str, Any]) -> MappingProfileSpec:
    return MappingProfileSpec.model_validate(raw)
