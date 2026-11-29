"""Canonical JSON and SHA-256 helpers. One encoding for every hash Memreda stores.

Canonical JSON: keys sorted, no whitespace, ASCII only, no NaN or infinity. Decimals are
never passed as numbers; callers convert them with ``decimal_str`` first, so the text is
exact and platform independent. Changing this encoding invalidates stored hashes and needs
a new format version (see ADR 0004, ADR 0006).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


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
