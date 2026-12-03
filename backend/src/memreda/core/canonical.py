"""Canonical JSON and SHA-256 helpers. One encoding for every hash Memreda stores.

Canonical JSON: keys sorted, no whitespace, ASCII only, no NaN or infinity. Decimals are
never passed as numbers; callers convert them with ``decimal_str`` first, so the text is
exact and platform independent. Changing this encoding invalidates stored hashes and needs
a new format version (see ADR 0004, ADR 0006).
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Any
from uuid import UUID

from memreda.core.decimal import decimal_str


def canonical_json(value: Any) -> str:
    """Deterministic JSON text. Raises ``ValueError`` for NaN, infinity or non-JSON types."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def sha256_lines(lines: list[Any]) -> str:
    """SHA-256 over canonical JSON values, one per line, each newline-terminated."""
    digest = hashlib.sha256()
    for line in lines:
        digest.update(canonical_json(line).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


# ---------------------------------------------------------------- strict values (canon-v1)
CANON_VERSION = "canon-v1"
INT_LIMIT = 2**63  # integers must fit a signed 64-bit value


def canonical_value(value: Any) -> Any:
    """Normalise ``value`` to plain JSON whose text is fully specified (``canon-v1``).

    The encoded text does not depend on incidental serializer behaviour:

    * ``None``, ``bool`` and ``int`` (|n| < 2**63) are kept; **floats are refused**, because
      their decimal text is implementation-defined. Callers pass exact values instead.
    * ``Decimal`` (finite) becomes ``decimal_str`` text (no exponent, no trailing zeros);
      ``Fraction`` becomes ``"numerator/denominator"`` in lowest terms.
    * ``str`` is Unicode NFC-normalised; dict keys must be strings, are NFC-normalised, and must
      stay distinct afterwards.
    * ``datetime`` must be timezone-aware and becomes UTC ``YYYY-MM-DDTHH:MM:SS.ffffffZ``;
      ``date`` becomes ``YYYY-MM-DD``; ``UUID`` lowercase hyphenated; a ``StrEnum`` its value.
    * tuples and lists become lists, in order; sets are refused (no defined order).

    ``canonical_json`` then sorts keys by code point, uses no whitespace, and escapes every
    non-ASCII character as ``\\uXXXX`` (UTF-16 surrogate pairs above U+FFFF).
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if not -INT_LIMIT < value < INT_LIMIT:
            raise ValueError("integer outside the signed 64-bit range")
        return value
    if isinstance(value, float):
        raise ValueError("floats are not canonical; pass a Decimal, Fraction or string")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite decimal")
        return decimal_str(value)
    if isinstance(value, Fraction):
        return f"{value.numerator}/{value.denominator}"
    if isinstance(value, Enum):
        return canonical_value(value.value)
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("naive datetimes are not canonical")
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("dict keys must be strings")
            name = unicodedata.normalize("NFC", key)
            if name in out:
                raise ValueError("dict keys collide after NFC normalisation")
            out[name] = canonical_value(item)
        return out
    if isinstance(value, list | tuple):
        return [canonical_value(item) for item in value]
    raise ValueError(f"{type(value).__name__} is not canonical")


def sha256_canonical_lines(lines: list[Any]) -> str:
    """``sha256_lines`` over ``canonical_value`` of each line (canon-v1)."""
    return sha256_lines([canonical_value(line) for line in lines])
