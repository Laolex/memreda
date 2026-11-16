"""Public interface of the ledger module: append-only, hash-chained entries.

Framework-free. The SQL implementation lives in ``persistence`` and is wired
in by the composition root. Replay and chain-verification endpoints are not
implemented yet; ``first_invalid_sequence`` verifies a chain in memory.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from memreda.ledger.domain.chain import (
    GENESIS_HASH,
    ChainedEntry,
    canonical_json,
    first_invalid_sequence,
)

__all__ = [
    "GENESIS_HASH",
    "LedgerEntry",
    "LedgerRepository",
    "canonical_json",
    "first_invalid_sequence",
]

LedgerEntry = ChainedEntry


class LedgerRepository(Protocol):
    """Bound to one tenant and one open transaction."""

    def append(
        self,
        *,
        payload_type: str,
        subject_id: UUID,
        payload: Mapping[str, Any],
        recorded_at: datetime,
    ) -> LedgerEntry:
        """Append the next entry of the tenant's chain. Appends are serialized per tenant."""
        ...

    def find_by_subject(self, payload_type: str, subject_id: UUID) -> LedgerEntry | None: ...

    def entries(self) -> list[LedgerEntry]:
        """All entries of the tenant's chain in sequence order."""
        ...
