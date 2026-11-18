"""Strict field parsers. Each returns a value or an ``IssueCode``; none guesses.

Dates and datetimes are parsed only with the profile's declared format.
Numbers are exact decimals; nothing is rounded.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, tzinfo
from decimal import Decimal

from memreda.core.decimal import exact_product, parse_strict_decimal, significant_digits
from memreda.ingestion.domain.issues import IssueCode
from memreda.ingestion.domain.profile import NumberFormat

MAX_MINOR = 2**63 - 1  # PostgreSQL bigint
MINOR_PER_MAJOR = Decimal(100)
MAX_MINOR_DECIMALS = 2
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def is_formula_like(value: str) -> bool:
    """Spreadsheet formula injection marker (security.md). Stored as text, never evaluated."""
    return value.startswith(FORMULA_PREFIXES)


def parse_date(value: str, fmt: str) -> date | IssueCode:
    try:
        return datetime.strptime(value, fmt).date()  # noqa: DTZ007 - date only
    except ValueError:
        return IssueCode.INVALID_DATE


def localize(naive: datetime, tz: tzinfo) -> datetime | IssueCode:
    """Attach ``tz``; nonexistent, ambiguous or out-of-range wall-clock times are refused."""
    early = naive.replace(tzinfo=tz, fold=0)
    late = naive.replace(tzinfo=tz, fold=1)
    if early.utcoffset() != late.utcoffset():
        return IssueCode.AMBIGUOUS_LOCAL_TIME  # repeated hour (DST fall back)
    try:
        round_trip = early.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
    except OverflowError:
        return IssueCode.INVALID_DATETIME  # the UTC instant is outside year 1..9999
    if round_trip != naive:
        return IssueCode.AMBIGUOUS_LOCAL_TIME  # skipped hour (DST spring forward)
    return early


def parse_datetime(value: str, fmt: str, store_tz: tzinfo) -> datetime | IssueCode:
    """Return an aware datetime in UTC. Without an offset, the store timezone applies.

    Total: instants that cannot be represented in UTC (year 1 or 9999 edges) are
    ``invalid_datetime``, never an exception.
    """
    try:
        parsed = datetime.strptime(value, fmt)  # noqa: DTZ007 - offset handled below
    except ValueError:
        return IssueCode.INVALID_DATETIME
    try:
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC)
        local = localize(parsed, store_tz)
        if isinstance(local, IssueCode):
            return local
        return local.astimezone(UTC)
    except OverflowError:
        return IssueCode.INVALID_DATETIME


def _strip_tokens(text: str, tokens: tuple[str, ...]) -> str:
    for token in tokens:
        if text.startswith(token):
            text = text[len(token) :].strip()
        elif text.endswith(token):
            text = text[: -len(token)].strip()
    return text


def parse_decimal(value: str, number: NumberFormat) -> Decimal | IssueCode:
    """Parse a locale-formatted number exactly.

    Thousands separators are only valid in groups of three digits; a value
    such as "1.23" with "." as thousands separator is invalid, not 123.
    Exponents, NaN, Infinity and other characters are invalid.
    """
    text = _strip_tokens(value.strip(), number.strip_tokens)
    sign = ""
    if text[:1] in "+-" and text:
        sign, text = text[0], text[1:]
    integer, sep, fraction = text.partition(number.decimal_separator)
    if sep and not fraction:
        return IssueCode.INVALID_NUMBER
    thousands = number.thousands_separator
    if thousands and thousands in integer:
        group = re.escape(thousands)
        if not re.fullmatch(rf"[0-9]{{1,3}}({group}[0-9]{{3}})+", integer):
            return IssueCode.INVALID_NUMBER
        integer = integer.replace(thousands, "")
    if thousands and thousands in fraction:
        return IssueCode.INVALID_NUMBER
    try:
        return parse_strict_decimal(sign + integer + ("." + fraction if sep else ""))
    except ValueError:
        return IssueCode.INVALID_NUMBER


def to_minor_units(amount: Decimal) -> int | IssueCode:
    """Major units (naira) to integer minor units (kobo), exactly.

    Total: sub-kobo precision is ``excess_precision``; anything above the bigint range
    (or too large to multiply exactly) is ``quantity_out_of_range``. Never rounds.
    """
    _, fractional = significant_digits(amount)
    if fractional > MAX_MINOR_DECIMALS:
        return IssueCode.EXCESS_PRECISION
    minor = exact_product(amount, MINOR_PER_MAJOR)
    # copy_abs, not abs(): abs() rounds to the ambient context precision.
    if minor is None or minor.copy_abs() > MAX_MINOR:
        return IssueCode.QUANTITY_OUT_OF_RANGE
    return int(minor)
