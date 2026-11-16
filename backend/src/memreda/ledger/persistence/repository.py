"""SQL adapter for ``LedgerRepository``. Inserts only; there is no update path."""

from __future__ import annotations

import zlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    Column,
    Connection,
    DateTime,
    Row,
    Table,
    Text,
    Uuid,
    func,
    insert,
    select,
)

from memreda.core.db import module_metadata
from memreda.ledger.domain.chain import ChainedEntry, next_entry

metadata = module_metadata("ledger")

entry = Table(
    "entry",
    metadata,
    Column("tenant_id", Uuid, primary_key=True),
    Column("sequence", BigInteger, primary_key=True),
    Column("prev_hash", CHAR(64), nullable=False),
    Column("entry_hash", CHAR(64), nullable=False),
    Column("payload_type", Text, nullable=False),
    Column("subject_id", Uuid, nullable=False),
    Column("payload", Text, nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False),
)

# Advisory-lock namespace for ledger appends (first key of the two-int form).
_LEDGER_LOCK_CLASS = 0x4C454447  # "LEDG"


def _tenant_lock_key(tenant_id: UUID) -> int:
    return zlib.crc32(tenant_id.bytes) - 2**31  # signed int4


def _to_entry(row: Row[tuple[Any, ...]]) -> ChainedEntry:
    m = row._mapping
    return ChainedEntry(
        tenant_id=m["tenant_id"],
        sequence=m["sequence"],
        prev_hash=m["prev_hash"],
        entry_hash=m["entry_hash"],
        payload_type=m["payload_type"],
        subject_id=m["subject_id"],
        payload=m["payload"],
        recorded_at=m["recorded_at"],
    )


class SqlLedgerRepository:
    def __init__(self, conn: Connection, tenant_id: UUID) -> None:
        self._conn = conn
        self._tenant_id = tenant_id

    def _last(self) -> ChainedEntry | None:
        row = self._conn.execute(
            select(entry)
            .where(entry.c.tenant_id == self._tenant_id)
            .order_by(entry.c.sequence.desc())
            .limit(1)
        ).first()
        return _to_entry(row) if row is not None else None

    def append(
        self,
        *,
        payload_type: str,
        subject_id: UUID,
        payload: Mapping[str, Any],
        recorded_at: datetime,
    ) -> ChainedEntry:
        # Serialize appends per tenant until this transaction ends, so the
        # chain head read below cannot change before our insert commits.
        self._conn.execute(
            select(
                func.pg_advisory_xact_lock(_LEDGER_LOCK_CLASS, _tenant_lock_key(self._tenant_id))
            )
        )
        new = next_entry(
            previous=self._last(),
            tenant_id=self._tenant_id,
            payload_type=payload_type,
            subject_id=subject_id,
            payload=payload,
            recorded_at=recorded_at,
        )
        self._conn.execute(
            insert(entry).values(
                tenant_id=new.tenant_id,
                sequence=new.sequence,
                prev_hash=new.prev_hash,
                entry_hash=new.entry_hash,
                payload_type=new.payload_type,
                subject_id=new.subject_id,
                payload=new.payload,
                recorded_at=new.recorded_at,
            )
        )
        return new

    def find_by_subject(self, payload_type: str, subject_id: UUID) -> ChainedEntry | None:
        row = self._conn.execute(
            select(entry).where(
                entry.c.tenant_id == self._tenant_id,
                entry.c.payload_type == payload_type,
                entry.c.subject_id == subject_id,
            )
        ).first()
        return _to_entry(row) if row is not None else None

    def entries(self) -> list[ChainedEntry]:
        rows = self._conn.execute(
            select(entry).where(entry.c.tenant_id == self._tenant_id).order_by(entry.c.sequence)
        )
        return [_to_entry(row) for row in rows]
