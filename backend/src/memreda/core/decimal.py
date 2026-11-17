"""Exact decimal handling shared by modules (architecture.md: quantities)."""

from __future__ import annotations

import re
from decimal import (
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)

# 38 significant digits. Inexact is trapped, so any operation that would round
# raises instead of silently losing precision (invariant I-D8).
DECIMAL_CONTEXT = Context(prec=38, traps=[InvalidOperation, DivisionByZero, Overflow, Inexact])

# [0-9], not \d: \d also matches non-ASCII digits (e.g. Arabic-Indic), which
# Decimal() would accept.
_STRICT_DECIMAL = re.compile(r"[+-]?[0-9]+(\.[0-9]+)?")


def parse_strict_decimal(text: str) -> Decimal:
    """Parse a plain decimal such as ``"12"``, ``"-0.50"``.

    Rejects exponents, ``NaN``/``Infinity``, separators, and surrounding
    whitespace. Callers normalize locale formats before calling this.
    """
    if not _STRICT_DECIMAL.fullmatch(text):
        raise ValueError("not a plain decimal number")
    with localcontext(DECIMAL_CONTEXT):
        return Decimal(text)


def decimal_places(value: Decimal) -> int:
    """Number of fractional digits as written (``Decimal("1.50")`` gives 2)."""
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError("not a finite decimal")
    return max(0, -exponent)


def decimal_str(value: Decimal) -> str:
    """Canonical plain text for API output: no exponent, no trailing zeros ("24", "0.5")."""
    text = format(value.normalize(DECIMAL_CONTEXT), "f")
    return "0" if text in ("-0", "") else text
