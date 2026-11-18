"""Exact decimal handling shared by modules (architecture.md: quantities; I-D8, I-D17).

Rules:

* Nothing here ever rounds. ``DECIMAL_CONTEXT`` traps ``Inexact``, so an
  operation that would lose digits raises instead.
* Untrusted input must never reach a context-dependent operation unchecked.
  Representability is decided from the digit *structure* (``significant_digits``),
  which involves no context, never rounds and never raises.
* Multiplication goes through ``exact_product``, which refuses operands whose
  combined digit count could exceed the context precision. For every value
  Memreda can store (at most 24 significant digits) the product is exact.
"""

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

# 100 significant digits: the product of two stored values (<= 24 digits each) needs
# 48, and sums of millions of them need a few more. Precision is not a storage limit;
# storage limits are checked explicitly (see catalog.domain.rules.fits_quantity).
EXACT_PRECISION = 100
DECIMAL_CONTEXT = Context(
    prec=EXACT_PRECISION,
    Emin=-999_999,
    Emax=999_999,
    traps=[InvalidOperation, DivisionByZero, Overflow, Inexact],
)

# [0-9], not \d: \d also matches non-ASCII digits (e.g. Arabic-Indic), which
# Decimal() would accept.
_STRICT_DECIMAL = re.compile(r"[+-]?[0-9]+(\.[0-9]+)?")


def parse_strict_decimal(text: str) -> Decimal:
    """Parse a plain decimal such as ``"12"``, ``"-0.50"``.

    Rejects exponents, ``NaN``/``Infinity``, separators, and surrounding
    whitespace. Callers normalize locale formats before calling this. The
    ``Decimal`` constructor is exact for any length of digits.
    """
    if not _STRICT_DECIMAL.fullmatch(text):
        raise ValueError("not a plain decimal number")
    with localcontext(DECIMAL_CONTEXT):
        return Decimal(text)


def significant_digits(value: Decimal) -> tuple[int, int]:
    """``(integer_digits, fractional_digits)`` ignoring trailing zeros.

    Pure structure: no context, no rounding, never raises for finite values.
    ``Decimal("1.50")`` gives ``(1, 1)``, ``Decimal("1200")`` gives ``(4, 0)``,
    ``Decimal("0.05")`` gives ``(0, 2)`` and any zero gives ``(0, 0)``.
    """
    _, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("not a finite decimal")
    count = len(digits)
    while count > 0 and digits[count - 1] == 0:
        count -= 1
        exponent += 1
    if count == 0:
        return 0, 0
    return max(0, count + exponent), max(0, -exponent)


def significant_decimal_places(value: Decimal) -> int:
    """Fractional digits that matter: ``1.500000`` has 1, ``1.0000001`` has 7."""
    return significant_digits(value)[1]


def decimal_places(value: Decimal) -> int:
    """Number of fractional digits as written (``Decimal("1.50")`` gives 2)."""
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError("not a finite decimal")
    return max(0, -exponent)


def exact_product(a: Decimal, b: Decimal) -> Decimal | None:
    """``a * b`` exactly, or ``None`` if it cannot be represented exactly.

    ``None`` means the product needs more than ``EXACT_PRECISION`` digits, which is
    far beyond anything storable, so callers treat it as out of range.
    """
    if len(a.as_tuple().digits) + len(b.as_tuple().digits) > EXACT_PRECISION:
        return None
    with localcontext(DECIMAL_CONTEXT):
        return a * b


def decimal_str(value: Decimal) -> str:
    """Canonical plain text: no exponent, no trailing zeros (``"24"``, ``"0.5"``).

    Context-free: ``format(..., "f")`` is exact, and trailing zeros are removed
    textually (no ``normalize``, which rounds to the context precision).
    """
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text
