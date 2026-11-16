"""Hash-chain rules for ledger entries (invariant I-L4). Pure functions only.

What is hashed
--------------
``entry_hash = SHA-256(prev_hash_hex_ascii || canonical_json(envelope))`` where
the envelope is::

    {"payload": ..., "payload_type": ..., "recorded_at": ..., "sequence": ...,
     "subject_id": ..., "tenant_id": ...}

Hashing the envelope rather than the bare payload means changing an entry's
type, position, time, or subject is also detected (see ADR 0001).

Canonical JSON: UTF-8, keys sorted, no insignificant whitespace, no floats
(money and quantities are integers or decimal strings), no NaN.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

GENESIS_HASH = "0" * 64

JsonValue = None | bool | int | str | list["JsonValue"] | dict[str, "JsonValue"]


def _reject_floats(value: Any, path: str = "$") -> None:
    if isinstance(value, float):
        raise TypeError(f"floats are not allowed in ledger payloads (at {path})")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"ledger payload keys must be strings (at {path})")
            _reject_floats(item, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            _reject_floats(item, f"{path}[{index}]")


def canonical_json(value: Any) -> str:
    _reject_floats(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class ChainedEntry:
    tenant_id: UUID
    sequence: int
    prev_hash: str
    entry_hash: str
    payload_type: str
    subject_id: UUID
    payload: str  # canonical JSON text, stored exactly as hashed
    recorded_at: datetime


def envelope_json(
    *,
    tenant_id: UUID,
    sequence: int,
    payload_type: str,
    subject_id: UUID,
    payload_json: str,
    recorded_at: datetime,
) -> str:
    if recorded_at.utcoffset() is None:
        raise ValueError("recorded_at must be timezone-aware")
    envelope = {
        "payload": json.loads(payload_json),
        "payload_type": payload_type,
        "recorded_at": recorded_at.astimezone(UTC).isoformat(timespec="microseconds"),
        "sequence": sequence,
        "subject_id": str(subject_id),
        "tenant_id": str(tenant_id),
    }
    return canonical_json(envelope)


def compute_entry_hash(prev_hash: str, envelope: str) -> str:
    return hashlib.sha256(prev_hash.encode("ascii") + envelope.encode("utf-8")).hexdigest()


def next_entry(
    *,
    previous: ChainedEntry | None,
    tenant_id: UUID,
    payload_type: str,
    subject_id: UUID,
    payload: Mapping[str, Any],
    recorded_at: datetime,
) -> ChainedEntry:
    if not payload_type:
        raise ValueError("payload_type must be non-empty")
    sequence = 1 if previous is None else previous.sequence + 1
    prev_hash = GENESIS_HASH if previous is None else previous.entry_hash
    payload_json = canonical_json(dict(payload))
    envelope = envelope_json(
        tenant_id=tenant_id,
        sequence=sequence,
        payload_type=payload_type,
        subject_id=subject_id,
        payload_json=payload_json,
        recorded_at=recorded_at,
    )
    return ChainedEntry(
        tenant_id=tenant_id,
        sequence=sequence,
        prev_hash=prev_hash,
        entry_hash=compute_entry_hash(prev_hash, envelope),
        payload_type=payload_type,
        subject_id=subject_id,
        payload=payload_json,
        recorded_at=recorded_at,
    )


def first_invalid_sequence(entries: Iterable[ChainedEntry]) -> int | None:
    """Verify a tenant's chain from genesis. Return the first bad sequence, or None."""
    expected_prev = GENESIS_HASH
    expected_sequence = 1
    for entry in entries:
        envelope = envelope_json(
            tenant_id=entry.tenant_id,
            sequence=entry.sequence,
            payload_type=entry.payload_type,
            subject_id=entry.subject_id,
            payload_json=entry.payload,
            recorded_at=entry.recorded_at,
        )
        if (
            entry.sequence != expected_sequence
            or entry.prev_hash != expected_prev
            or entry.payload != canonical_json(json.loads(entry.payload))
            or entry.entry_hash != compute_entry_hash(entry.prev_hash, envelope)
        ):
            return entry.sequence
        expected_prev = entry.entry_hash
        expected_sequence += 1
    return None
