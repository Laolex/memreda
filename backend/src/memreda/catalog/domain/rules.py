"""Pure catalog rules: normalization, identifiers, units, supplier terms.

No I/O and no framework imports. Unit conversion is exact (invariant I-D8):
there is no rounding anywhere. A result that cannot be represented within
``MAX_QTY_DECIMALS`` fractional digits is rejected, never rounded.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from memreda.core.decimal import DECIMAL_CONTEXT, decimal_places, parse_strict_decimal
from memreda.core.errors import DomainError

DEFAULT_TIMEZONE = "Africa/Lagos"
DEFAULT_CURRENCY = "NGN"
SUPPORTED_CURRENCIES = frozenset({DEFAULT_CURRENCY})  # multi-currency is out of scope
MAX_QTY_DECIMALS = 6
MAX_FACTOR_DECIMALS = 6
MAX_QTY_INTEGER_DIGITS = 18  # numeric(24, 6)

_WHITESPACE = re.compile(r"\s+")
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/]{0,63}")


class BaseUnit(StrEnum):
    """The smallest unit a product is sold in. ``each`` is discrete (integer only)."""

    EACH = "each"
    KG = "kg"
    G = "g"
    LITRE = "litre"
    ML = "ml"

    @property
    def is_discrete(self) -> bool:
        return self is BaseUnit.EACH


class AliasKind(StrEnum):
    CODE = "code"
    NAME = "name"


class CatalogRuleViolation(DomainError):
    def __init__(self, code: str, detail: str, **extensions: Any) -> None:
        super().__init__(code, 422, "Invalid catalog data", detail, **extensions)


def normalize_text(value: str) -> str:
    """Canonical form for alias and unit matching.

    NFKC (so full-width and compatibility characters match), case-folded,
    internal whitespace collapsed to one space, ends trimmed. Punctuation is
    kept: "Coke 50cl" and "Coke-50cl" are different aliases. Idempotent.
    """
    folded = unicodedata.normalize("NFKC", value).casefold()
    return _WHITESPACE.sub(" ", folded).strip()


def normalize_unit(value: str) -> str:
    return normalize_text(value)


def validate_code(value: str, *, field: str) -> str:
    """Store codes, SKUs and supplier codes: 1-64 chars, no spaces, case kept."""
    if not _CODE.fullmatch(value):
        raise CatalogRuleViolation(
            f"invalid_{field}",
            f"{field} must be 1-64 characters: letters, digits, '.', '_', '-', '/'",
        )
    return value


def validate_name(value: str, *, field: str = "name") -> str:
    cleaned = _WHITESPACE.sub(" ", value).strip()
    if not cleaned or len(cleaned) > 200 or any(unicodedata.category(c) == "Cc" for c in value):
        raise CatalogRuleViolation(f"invalid_{field}", f"{field} must be 1-200 printable chars")
    return cleaned


def validate_timezone(value: str) -> str:
    if value not in available_timezones():
        raise CatalogRuleViolation("invalid_timezone", "Unknown IANA timezone")
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError:
        raise CatalogRuleViolation("invalid_timezone", "Unknown IANA timezone") from None
    return value


def parse_factor(text: str) -> Decimal:
    """A unit conversion factor: an exact decimal > 0 with at most 6 decimals."""
    try:
        factor = parse_strict_decimal(text.strip())
    except ValueError:
        raise CatalogRuleViolation(
            "invalid_conversion_factor", "Factor must be a plain decimal number"
        ) from None
    if factor <= 0 or decimal_places(factor) > MAX_FACTOR_DECIMALS:
        raise CatalogRuleViolation(
            "invalid_conversion_factor", "Factor must be > 0 with at most 6 decimal places"
        )
    if factor >= Decimal(10) ** 12:
        raise CatalogRuleViolation("invalid_conversion_factor", "Factor is too large")
    return factor


class ConversionError(StrEnum):
    UNKNOWN_UNIT = "unknown_unit"
    EXCESS_PRECISION = "excess_precision"
    NON_INTEGER_DISCRETE = "non_integer_discrete_quantity"
    OUT_OF_RANGE = "quantity_out_of_range"


def fits_quantity(value: Decimal) -> bool:
    """Representable in numeric(24, 6) without rounding."""
    return (
        decimal_places(value.normalize(DECIMAL_CONTEXT)) <= MAX_QTY_DECIMALS
        and abs(value) < Decimal(10) ** MAX_QTY_INTEGER_DIGITS
    )


def to_base_qty(
    quantity: Decimal,
    unit: str | None,
    *,
    base_unit: BaseUnit,
    conversions: dict[str, Decimal],
) -> Decimal | ConversionError:
    """``base_qty = quantity * factor`` exactly. ``conversions`` maps normalized unit -> factor.

    Rounding rule: none. If the exact product has more than 6 fractional
    digits it is ``excess_precision``; if the base unit is discrete and the
    product is not an integer it is ``non_integer_discrete_quantity``.
    """
    if unit is None or normalize_unit(unit) in ("", base_unit.value):
        factor = Decimal(1)
    else:
        found = conversions.get(normalize_unit(unit))
        if found is None:
            return ConversionError.UNKNOWN_UNIT
        factor = found
    with localcontext(DECIMAL_CONTEXT):
        base = quantity * factor
    if decimal_places(base.normalize(DECIMAL_CONTEXT)) > MAX_QTY_DECIMALS:
        return ConversionError.EXCESS_PRECISION
    if not fits_quantity(base):
        return ConversionError.OUT_OF_RANGE
    if base_unit.is_discrete and base != base.to_integral_value():
        return ConversionError.NON_INTEGER_DISCRETE
    return base


def from_base_qty(base_qty: Decimal, factor: Decimal) -> Decimal:
    """Inverse conversion. Exact when ``base_qty`` came from ``to_base_qty``."""
    with localcontext(DECIMAL_CONTEXT):
        return base_qty / factor


@dataclass(frozen=True, slots=True)
class TermsWindow:
    valid_from: date
    valid_to: date | None  # inclusive; None = open-ended

    def overlaps(self, other: TermsWindow) -> bool:
        self_end = self.valid_to or date.max
        other_end = other.valid_to or date.max
        return self.valid_from <= other_end and other.valid_from <= self_end


def validate_supplier_terms(
    *,
    pack_size_base_qty: Decimal,
    base_unit: BaseUnit,
    moq_packs: int,
    unit_cost_minor: int,
    currency: str,
    lead_time_days_min: int,
    lead_time_days_max: int,
    window: TermsWindow,
) -> None:
    if pack_size_base_qty <= 0 or not fits_quantity(pack_size_base_qty):
        raise CatalogRuleViolation("invalid_pack_size", "Pack size must be > 0, <= 6 decimals")
    if base_unit.is_discrete and pack_size_base_qty != pack_size_base_qty.to_integral_value():
        raise CatalogRuleViolation("invalid_pack_size", "Pack size of a discrete product is whole")
    if moq_packs < 1:
        raise CatalogRuleViolation("invalid_moq", "Minimum order quantity is at least 1 pack")
    if unit_cost_minor < 0:
        raise CatalogRuleViolation("invalid_unit_cost", "Pack cost cannot be negative")
    if currency not in SUPPORTED_CURRENCIES:
        raise CatalogRuleViolation("unsupported_currency", "Only NGN is supported")
    if not 0 <= lead_time_days_min <= lead_time_days_max <= 365:
        raise CatalogRuleViolation(
            "invalid_lead_time", "Lead time must satisfy 0 <= min <= max <= 365 days"
        )
    if window.valid_to is not None and window.valid_to < window.valid_from:
        raise CatalogRuleViolation("invalid_validity", "valid_to is before valid_from")
