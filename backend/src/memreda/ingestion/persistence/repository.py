"""SQL adapter for ``IngestionRepository`` (SQLAlchemy Core, PostgreSQL).

f-strings in SQL below only splice in the module constants ``_ACTIVE_NOW``
and ``_ACTIVE_AS_OF``; every value is a bound parameter.
"""

# ruff: noqa: S608

from __future__ import annotations

import zlib
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    ARRAY,
    CHAR,
    BigInteger,
    Column,
    Connection,
    Date,
    DateTime,
    Integer,
    Numeric,
    Table,
    Text,
    Uuid,
    and_,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from memreda.core.db import module_metadata
from memreda.core.decimal import decimal_str
from memreda.core.errors import TransactionConflict
from memreda.ingestion.api import (
    ActiveIndex,
    BatchRollupRow,
    BatchState,
    BatchSummary,
    CoverageRecord,
    DatasetKind,
    ExposureFacts,
    ImportBatch,
    InventoryCandidate,
    InventoryEvidence,
    Issue,
    IssueCode,
    MappingProfile,
    MappingProfileSpec,
    RetractionRecord,
    RowIssueRecord,
    RunSummary,
    SalesAggregate,
    SalesCandidate,
    Severity,
    SourceFile,
    TraceRecord,
    UnresolvedReference,
    ValidationRun,
    raw_row_id,
)

metadata = module_metadata("ingestion")


def _ts(name: str, nullable: bool = False) -> Column[Any]:
    return Column(name, DateTime(timezone=True), nullable=nullable)


source_file = Table(
    "source_file",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("content_sha256", CHAR(64), nullable=False),
    Column("byte_size", BigInteger),
    Column("storage_key", Text),
    Column("created_by", Text),
    _ts("created_at"),
)
mapping_profile = Table(
    "mapping_profile",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("name", Text),
    Column("version", Integer),
    Column("dataset_kind", Text),
    Column("spec", JSONB),
    Column("spec_sha256", CHAR(64)),
    Column("created_by", Text),
    _ts("created_at"),
)
import_batch = Table(
    "import_batch",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("store_id", Uuid),
    Column("source_file_id", Uuid),
    Column("profile_id", Uuid),
    Column("dataset_kind", Text),
    Column("original_filename", Text),
    Column("media_type", Text),
    Column("state", Text),
    Column("latest_run", Integer),
    Column("failure_code", Text),
    Column("created_by", Text),
    _ts("created_at"),
    _ts("updated_at"),
    _ts("committed_at", True),
    Column("committed_by", Text),
    Column("origin", Text),
)
raw_row = Table(
    "raw_row",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("batch_id", Uuid),
    Column("line_number", Integer),
    Column("cells", ARRAY(Text)),
)
validation_run = Table(
    "validation_run",
    metadata,
    Column("tenant_id", Uuid, nullable=False),
    Column("batch_id", Uuid, primary_key=True),
    Column("run_number", Integer, primary_key=True),
    Column("outcome", Text),
    Column("rows_total", Integer),
    Column("rows_accepted", Integer),
    Column("rows_rejected", Integer),
    Column("rows_with_warnings", Integer),
    Column("result_sha256", CHAR(64)),
    Column("profile", JSONB),
    Column("created_by", Text),
    _ts("created_at"),
)
row_issue = Table(
    "row_issue",
    metadata,
    Column("tenant_id", Uuid, nullable=False),
    Column("batch_id", Uuid, primary_key=True),
    Column("run_number", Integer, primary_key=True),
    Column("ordinal", Integer, primary_key=True),
    Column("line_number", Integer),
    Column("column_name", Text),
    Column("code", Text),
    Column("severity", Text),
    Column("raw_value", Text),
    Column("message", Text),
    Column("details", JSONB),
)
sales_observation = Table(
    "sales_observation",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("store_id", Uuid),
    Column("product_id", Uuid),
    Column("batch_id", Uuid),
    Column("raw_row_id", Uuid),
    Column("business_date", Date),
    Column("granularity", Text),
    _ts("sold_at", True),
    Column("line_id", Text),
    Column("source_quantity", Numeric(24, 6)),
    Column("source_unit", Text),
    Column("quantity_base_qty", Numeric(24, 6)),
    Column("revenue_minor", BigInteger),
    Column("unit_price_minor", BigInteger),
    Column("currency", CHAR(3)),
    Column("value_kind", Text),
    _ts("recorded_at"),
)
inventory_snapshot = Table(
    "inventory_snapshot",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("store_id", Uuid),
    Column("product_id", Uuid),
    Column("batch_id", Uuid),
    Column("raw_row_id", Uuid),
    _ts("observed_at"),
    Column("business_date", Date),
    Column("source_quantity", Numeric(24, 6)),
    Column("source_unit", Text),
    Column("on_hand_base_qty", Numeric(24, 6)),
    Column("value_kind", Text),
    _ts("recorded_at"),
)
coverage_record = Table(
    "coverage_record",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("store_id", Uuid),
    Column("batch_id", Uuid),
    Column("scope", Text),
    Column("start_date", Date),
    Column("end_date", Date),
    _ts("recorded_at"),
)
batch_retraction = Table(
    "batch_retraction",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("batch_id", Uuid),
    Column("reason", Text),
    Column("retracted_by", Text),
    _ts("recorded_at"),
)

_STORE_LOCK_CLASS = 0x494E4753  # "INGS"
INSERT_CHUNK = 2_000

# Batches whose data is part of the record as known at :as_of (I-D11).
_ACTIVE_AS_OF = """
    SELECT b.id FROM ingestion.import_batch b
    WHERE b.tenant_id = :tenant AND b.store_id = :store
      AND b.committed_at IS NOT NULL AND b.committed_at <= :as_of
      AND NOT EXISTS (
          SELECT 1 FROM ingestion.batch_retraction r
          WHERE r.tenant_id = b.tenant_id AND r.batch_id = b.id AND r.recorded_at <= :as_of)
"""
# Batches whose data is part of the current record (used for conflict checks).
_ACTIVE_NOW = """
    SELECT b.id FROM ingestion.import_batch b
    WHERE b.tenant_id = :tenant AND b.store_id = :store AND b.state = 'committed'
      AND b.id <> :exclude
"""


def _batch(m: Any) -> ImportBatch:
    return ImportBatch(
        id=m["id"],
        tenant_id=m["tenant_id"],
        store_id=m["store_id"],
        source_file_id=m["source_file_id"],
        profile_id=m["profile_id"],
        dataset_kind=DatasetKind(m["dataset_kind"]),
        original_filename=m["original_filename"],
        media_type=m["media_type"],
        state=BatchState(m["state"]),
        latest_run=m["latest_run"],
        created_by=m["created_by"],
        created_at=m["created_at"],
        updated_at=m["updated_at"],
        committed_at=m["committed_at"],
        committed_by=m["committed_by"],
        failure_code=m["failure_code"],
        origin=m["origin"],
    )


def _source(m: Any) -> SourceFile:
    return SourceFile(
        m["id"],
        m["tenant_id"],
        m["content_sha256"],
        m["byte_size"],
        m["storage_key"],
        m["created_by"],
        m["created_at"],
    )


def _profile(m: Any) -> MappingProfile:
    return MappingProfile(
        m["id"],
        m["tenant_id"],
        m["name"],
        m["version"],
        MappingProfileSpec.model_validate(m["spec"]),
        m["spec_sha256"],
        m["created_by"],
        m["created_at"],
    )


def _chunks(rows: Sequence[Any], size: int = INSERT_CHUNK) -> Any:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


class SqlIngestionRepository:
    def __init__(self, conn: Connection, tenant_id: UUID) -> None:
        self._conn = conn
        self._t = tenant_id

    def _params(self, **kw: Any) -> dict[str, Any]:
        return {"tenant": self._t, **kw}

    # ---------------------------------------------------------------- files, profiles
    def find_source_file(self, content_sha256: str) -> SourceFile | None:
        c = source_file.c
        row = self._conn.execute(
            select(source_file).where(c.tenant_id == self._t, c.content_sha256 == content_sha256)
        ).first()
        return _source(row._mapping) if row else None

    def add_source_file(self, f: SourceFile) -> SourceFile:
        self._conn.execute(
            pg_insert(source_file)
            .values(
                id=f.id,
                tenant_id=self._t,
                content_sha256=f.content_sha256,
                byte_size=f.byte_size,
                storage_key=f.storage_key,
                created_by=f.created_by,
                created_at=f.created_at,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "content_sha256"])
        )
        found = self.find_source_file(f.content_sha256)
        assert found is not None  # noqa: S101 - inserted or already present
        return found

    def get_source_file(self, source_file_id: UUID) -> SourceFile | None:
        c = source_file.c
        row = self._conn.execute(
            select(source_file).where(c.tenant_id == self._t, c.id == source_file_id)
        ).first()
        return _source(row._mapping) if row else None

    def add_profile(self, p: MappingProfile) -> None:
        self._conn.execute(
            insert(mapping_profile).values(
                id=p.id,
                tenant_id=self._t,
                name=p.name,
                version=p.version,
                dataset_kind=p.spec.dataset_kind.value,
                spec=p.spec.model_dump(mode="json"),
                spec_sha256=p.spec_sha256,
                created_by=p.created_by,
                created_at=p.created_at,
            )
        )

    def latest_profile_version(self, name: str) -> int | None:
        c = mapping_profile.c
        value = self._conn.execute(
            select(func.max(c.version)).where(c.tenant_id == self._t, c.name == name)
        ).scalar()
        return int(value) if value is not None else None

    def get_profile(self, profile_id: UUID) -> MappingProfile | None:
        c = mapping_profile.c
        row = self._conn.execute(
            select(mapping_profile).where(c.tenant_id == self._t, c.id == profile_id)
        ).first()
        return _profile(row._mapping) if row else None

    # ---------------------------------------------------------------- batches
    def add_batch(self, b: ImportBatch) -> None:
        self._conn.execute(
            insert(import_batch).values(
                id=b.id,
                tenant_id=self._t,
                store_id=b.store_id,
                source_file_id=b.source_file_id,
                profile_id=b.profile_id,
                dataset_kind=b.dataset_kind.value,
                original_filename=b.original_filename,
                media_type=b.media_type,
                state=b.state.value,
                latest_run=b.latest_run,
                created_by=b.created_by,
                created_at=b.created_at,
                updated_at=b.updated_at,
                origin=b.origin,
            )
        )

    def get_batch(self, batch_id: UUID, *, for_update: bool = False) -> ImportBatch | None:
        c = import_batch.c
        stmt = select(import_batch).where(c.tenant_id == self._t, c.id == batch_id)
        if for_update:
            stmt = stmt.with_for_update()
        row = self._conn.execute(stmt).first()
        return _batch(row._mapping) if row else None

    def find_live_batch(
        self, store_id: UUID, source_file_id: UUID, profile_id: UUID
    ) -> ImportBatch | None:
        c = import_batch.c
        row = self._conn.execute(
            select(import_batch).where(
                c.tenant_id == self._t,
                c.store_id == store_id,
                c.source_file_id == source_file_id,
                c.profile_id == profile_id,
                c.state.in_(
                    [
                        s.value
                        for s in (BatchState.UPLOADED, BatchState.VALIDATED, BatchState.COMMITTED)
                    ]
                ),
            )
        ).first()
        return _batch(row._mapping) if row else None

    def transition(
        self,
        batch_id: UUID,
        expected: BatchState,
        new: BatchState,
        at: datetime,
        *,
        latest_run: int | None = None,
        committed_by: str | None = None,
        failure_code: str | None = None,
    ) -> None:
        c = import_batch.c
        values: dict[str, Any] = {"state": new.value, "updated_at": at}
        if latest_run is not None:
            values["latest_run"] = latest_run
        if new is BatchState.COMMITTED:
            values["committed_at"] = at
            values["committed_by"] = committed_by
        if failure_code is not None:
            values["failure_code"] = failure_code
        result = self._conn.execute(
            update(import_batch)
            .where(c.tenant_id == self._t, c.id == batch_id, c.state == expected.value)
            .values(**values)
        )
        if result.rowcount != 1:
            raise TransactionConflict("batch_state_changed")

    # ---------------------------------------------------------------- validation output
    def has_raw_rows(self, batch_id: UUID) -> bool:
        c = raw_row.c
        return (
            self._conn.execute(
                select(c.id).where(c.tenant_id == self._t, c.batch_id == batch_id).limit(1)
            ).first()
            is not None
        )

    def add_raw_rows(self, batch_id: UUID, rows: Sequence[tuple[int, tuple[str, ...]]]) -> None:
        payload = [
            {
                "id": raw_row_id(batch_id, line),
                "tenant_id": self._t,
                "batch_id": batch_id,
                "line_number": line,
                "cells": list(cells),
            }
            for line, cells in rows
        ]
        for chunk in _chunks(payload):
            self._conn.execute(insert(raw_row), chunk)

    def add_validation_run(self, r: ValidationRun) -> None:
        self._conn.execute(
            insert(validation_run).values(
                tenant_id=self._t,
                batch_id=r.batch_id,
                run_number=r.run_number,
                outcome=r.outcome,
                rows_total=r.rows_total,
                rows_accepted=r.rows_accepted,
                rows_rejected=r.rows_rejected,
                rows_with_warnings=r.rows_with_warnings,
                result_sha256=r.result_sha256,
                profile=r.profile,
                created_by=r.created_by,
                created_at=r.created_at,
            )
        )

    def get_validation_run(self, batch_id: UUID, run_number: int) -> ValidationRun | None:
        c = validation_run.c
        row = self._conn.execute(
            select(validation_run).where(
                c.tenant_id == self._t, c.batch_id == batch_id, c.run_number == run_number
            )
        ).first()
        if row is None:
            return None
        m = row._mapping
        return ValidationRun(
            m["batch_id"],
            m["run_number"],
            m["outcome"],
            m["rows_total"],
            m["rows_accepted"],
            m["rows_rejected"],
            m["rows_with_warnings"],
            m["result_sha256"],
            m["profile"],
            m["created_by"],
            m["created_at"],
        )

    def add_issues(self, batch_id: UUID, run_number: int, issues: Sequence[RowIssueRecord]) -> None:
        payload = [
            {
                "tenant_id": self._t,
                "batch_id": batch_id,
                "run_number": run_number,
                "ordinal": r.ordinal,
                "line_number": r.issue.line_number,
                "column_name": r.issue.column,
                "code": r.issue.code.value,
                "severity": r.issue.severity.value,
                "raw_value": r.issue.raw_value,
                "message": r.issue.message,
                "details": r.issue.details,
            }
            for r in issues
        ]
        for chunk in _chunks(payload):
            self._conn.execute(insert(row_issue), chunk)

    def list_issues(
        self,
        batch_id: UUID,
        run_number: int,
        *,
        severity: Severity | None,
        code: str | None,
        after: int | None,
        limit: int,
    ) -> list[RowIssueRecord]:
        c = row_issue.c
        stmt = select(row_issue).where(
            c.tenant_id == self._t, c.batch_id == batch_id, c.run_number == run_number
        )
        if severity is not None:
            stmt = stmt.where(c.severity == severity.value)
        if code is not None:
            stmt = stmt.where(c.code == code)
        if after is not None:
            stmt = stmt.where(c.ordinal > after)
        rows = self._conn.execute(stmt.order_by(c.ordinal).limit(limit))
        return [
            RowIssueRecord(
                r.ordinal,
                Issue(
                    IssueCode(r.code),
                    r.line_number,
                    r.message,
                    r.column_name,
                    r.raw_value,
                    dict(r.details or {}),
                ),
            )
            for r in rows
        ]

    # ---------------------------------------------------------------- locks and checks
    def lock_store(self, store_id: UUID, *, exclusive: bool) -> None:
        key = zlib.crc32(self._t.bytes + store_id.bytes) - 2**31
        fn = func.pg_advisory_xact_lock if exclusive else func.pg_advisory_xact_lock_shared
        self._conn.execute(select(fn(_STORE_LOCK_CLASS, key)))

    def last_knowledge_time(self, store_id: UUID) -> datetime | None:
        value = self._conn.execute(
            text(
                "SELECT greatest("
                " (SELECT max(committed_at) FROM ingestion.import_batch"
                "   WHERE tenant_id = :tenant AND store_id = :store),"
                " (SELECT max(r.recorded_at) FROM ingestion.batch_retraction r"
                "   JOIN ingestion.import_batch b ON b.id = r.batch_id"
                "   WHERE r.tenant_id = :tenant AND b.store_id = :store))"
            ),
            self._params(store=store_id),
        ).scalar()
        return value if isinstance(value, datetime) else None

    def active_index(
        self,
        store_id: UUID,
        start: date,
        end: date,
        exclude_batch: UUID,
        *,
        kind: DatasetKind,
        with_line_ids: bool,
    ) -> ActiveIndex:
        p = self._params(store=store_id, start=start, end=end, exclude=exclude_batch)
        base = (
            f"FROM ingestion.sales_observation o WHERE o.tenant_id = :tenant"
            f" AND o.store_id = :store AND o.business_date BETWEEN :start AND :end"
            f" AND o.batch_id IN ({_ACTIVE_NOW})"
        )
        index = ActiveIndex()
        if kind is DatasetKind.INVENTORY_SNAPSHOT:
            for r in self._conn.execute(
                text(
                    "SELECT o.product_id, o.observed_at, o.batch_id"
                    " FROM ingestion.inventory_snapshot o WHERE o.tenant_id = :tenant"
                    " AND o.store_id = :store AND o.business_date BETWEEN :start AND :end"
                    f" AND o.batch_id IN ({_ACTIVE_NOW})"
                ),
                p,
            ):
                index.inventory[(r.product_id, r.observed_at)] = r.batch_id
            return index
        for r in self._conn.execute(
            text(
                "SELECT o.product_id, o.business_date, o.granularity,"
                " (array_agg(o.batch_id))[1] AS batch_id "
                f"{base} GROUP BY o.product_id, o.business_date, o.granularity"
            ),
            p,
        ):
            target = index.daily if r.granularity == "daily" else index.line_product_dates
            target[(r.product_id, r.business_date)] = r.batch_id
        for r in self._conn.execute(
            text(
                "SELECT o.business_date, o.line_id IS NULL AS unidentified,"
                " (array_agg(o.batch_id))[1] AS batch_id "
                f"{base} AND o.granularity = 'line' GROUP BY 1, 2"
            ),
            p,
        ):
            target2 = (
                index.unidentified_line_dates if r.unidentified else index.identified_line_dates
            )
            target2[r.business_date] = r.batch_id
        if with_line_ids:
            for r in self._conn.execute(
                text(
                    "SELECT o.business_date, o.line_id, o.batch_id "
                    f"{base} AND o.granularity = 'line' AND o.line_id IS NOT NULL"
                ),
                p,
            ):
                index.line_ids[(r.business_date, r.line_id)] = r.batch_id
        for s, e, batch in self._coverage_now(store_id, start, end, exclude_batch):
            day = max(s, start)
            while day <= min(e, end):
                index.covered_dates[day] = batch
                day += timedelta(days=1)
        return index

    def _coverage_now(
        self, store_id: UUID, start: date, end: date, exclude: UUID
    ) -> list[tuple[date, date, UUID]]:
        rows = self._conn.execute(
            text(
                "SELECT c.start_date, c.end_date, c.batch_id FROM ingestion.coverage_record c"
                " WHERE c.tenant_id = :tenant AND c.store_id = :store"
                " AND c.start_date <= :end AND c.end_date >= :start"
                f" AND c.batch_id IN ({_ACTIVE_NOW})"
            ),
            self._params(store=store_id, start=start, end=end, exclude=exclude),
        )
        return [(r.start_date, r.end_date, r.batch_id) for r in rows]

    def active_coverage(
        self, store_id: UUID, start: date, end: date, exclude_batch: UUID
    ) -> list[tuple[date, date]]:
        return [(s, e) for s, e, _ in self._coverage_now(store_id, start, end, exclude_batch)]

    def sales_dates_of_other_batches(
        self, store_id: UUID, start: date, end: date, exclude_batch: UUID
    ) -> set[date]:
        rows = self._conn.execute(
            text(
                "SELECT DISTINCT o.business_date FROM ingestion.sales_observation o"
                " WHERE o.tenant_id = :tenant AND o.store_id = :store"
                " AND o.business_date BETWEEN :start AND :end"
                f" AND o.batch_id IN ({_ACTIVE_NOW})"
            ),
            self._params(store=store_id, start=start, end=end, exclude=exclude_batch),
        )
        return set(rows.scalars())

    # ---------------------------------------------------------------- read models
    def _batch_summary(self, m: Any) -> BatchSummary:
        run = None
        if m["run_number"] is not None:
            run = RunSummary(
                m["run_number"],
                m["run_outcome"],
                m["run_rows_total"],
                m["run_rows_accepted"],
                m["run_rows_rejected"],
                m["run_rows_with_warnings"],
                m["run_result_sha256"],
                m["run_by"],
                m["run_at"],
            )
        retraction = None
        if m["retracted_at"] is not None:
            retraction = RetractionRecord(
                m["retraction_reason"], m["retracted_by"], m["retracted_at"]
            )
        return BatchSummary(
            batch=_batch(m),
            source_sha256=m["source_sha256"],
            source_byte_size=m["source_size"],
            profile_name=m["profile_name"],
            profile_version=m["profile_version"],
            profile_spec_sha256=m["profile_spec_sha256"],
            latest_run=run,
            retraction=retraction,
        )

    _SUMMARY_SELECT = (
        "SELECT b.*, f.content_sha256 AS source_sha256, f.byte_size AS source_size,"
        " p.name AS profile_name, p.version AS profile_version,"
        " p.spec_sha256 AS profile_spec_sha256,"
        " v.run_number, v.outcome AS run_outcome, v.rows_total AS run_rows_total,"
        " v.rows_accepted AS run_rows_accepted, v.rows_rejected AS run_rows_rejected,"
        " v.rows_with_warnings AS run_rows_with_warnings, v.result_sha256 AS run_result_sha256,"
        " v.created_by AS run_by, v.created_at AS run_at,"
        " r.reason AS retraction_reason, r.retracted_by, r.recorded_at AS retracted_at"
        " FROM ingestion.import_batch b"
        " JOIN ingestion.source_file f ON f.tenant_id = b.tenant_id AND f.id = b.source_file_id"
        " JOIN ingestion.mapping_profile p ON p.tenant_id = b.tenant_id AND p.id = b.profile_id"
        " LEFT JOIN ingestion.validation_run v ON v.tenant_id = b.tenant_id"
        "  AND v.batch_id = b.id AND v.run_number = b.latest_run"
        " LEFT JOIN ingestion.batch_retraction r ON r.tenant_id = b.tenant_id"
        "  AND r.batch_id = b.id"
    )

    def list_batch_summaries(
        self,
        *,
        store_id: UUID | None,
        states: Sequence[BatchState] | None,
        before: tuple[datetime, UUID] | None,
        limit: int,
    ) -> list[BatchSummary]:
        where = ["b.tenant_id = :tenant"]
        params: dict[str, Any] = {"tenant": self._t, "n": limit}
        if store_id is not None:
            where.append("b.store_id = :store")
            params["store"] = store_id
        if states:
            where.append("b.state = ANY(:states)")
            params["states"] = [state.value for state in states]
        if before is not None:
            where.append("(b.created_at, b.id) < (:before_at, :before_id)")
            params["before_at"], params["before_id"] = before
        rows = self._conn.execute(
            text(
                f"{self._SUMMARY_SELECT} WHERE {' AND '.join(where)}"
                " ORDER BY b.created_at DESC, b.id DESC LIMIT :n"
            ),
            params,
        )
        return [self._batch_summary(r._mapping) for r in rows]

    def get_batch_summary(self, batch_id: UUID) -> BatchSummary | None:
        row = self._conn.execute(
            text(f"{self._SUMMARY_SELECT} WHERE b.tenant_id = :tenant AND b.id = :id"),
            {"tenant": self._t, "id": batch_id},
        ).first()
        return self._batch_summary(row._mapping) if row else None

    def list_validation_runs(self, batch_id: UUID) -> list[ValidationRun]:
        c = validation_run.c
        rows = self._conn.execute(
            select(validation_run)
            .where(c.tenant_id == self._t, c.batch_id == batch_id)
            .order_by(c.run_number)
        )
        return [
            ValidationRun(
                m["batch_id"],
                m["run_number"],
                m["outcome"],
                m["rows_total"],
                m["rows_accepted"],
                m["rows_rejected"],
                m["rows_with_warnings"],
                m["result_sha256"],
                m["profile"],
                m["created_by"],
                m["created_at"],
            )
            for m in (r._mapping for r in rows)
        ]

    def get_raw_row(self, batch_id: UUID, line_number: int) -> tuple[str, ...] | None:
        c = raw_row.c
        cells = self._conn.execute(
            select(c.cells).where(
                c.tenant_id == self._t, c.batch_id == batch_id, c.line_number == line_number
            )
        ).scalar()
        return tuple(cells) if cells is not None else None

    def list_profiles(self, *, kind: DatasetKind | None, latest_only: bool) -> list[MappingProfile]:
        c = mapping_profile.c
        stmt = select(mapping_profile).where(c.tenant_id == self._t)
        if kind is not None:
            stmt = stmt.where(c.dataset_kind == kind.value)
        if latest_only:
            newest = (
                select(c.name.label("name"), func.max(c.version).label("version"))
                .where(c.tenant_id == self._t)
                .group_by(c.name)
                .subquery()
            )
            stmt = stmt.join(newest, and_(c.name == newest.c.name, c.version == newest.c.version))
        stmt = stmt.order_by(c.name, c.version.desc())
        return [_profile(r._mapping) for r in self._conn.execute(stmt)]

    def unresolved_references(self, store_id: UUID | None, limit: int) -> list[UnresolvedReference]:
        store_filter = " AND b.store_id = :store" if store_id is not None else ""
        params: dict[str, Any] = {"tenant": self._t, "n": limit}
        if store_id is not None:
            params["store"] = store_id
        rows = self._conn.execute(
            text(
                "SELECT i.code, i.column_name, i.raw_value, count(*) AS n,"
                " min(i.line_number) AS first_line, array_agg(DISTINCT i.batch_id) AS batches"
                " FROM ingestion.row_issue i JOIN ingestion.import_batch b"
                "  ON b.tenant_id = i.tenant_id AND b.id = i.batch_id"
                "  AND b.latest_run = i.run_number"
                " WHERE i.tenant_id = :tenant AND b.state IN ('uploaded', 'validated')"
                f"{store_filter}"
                " AND i.code IN ('unknown_product', 'ambiguous_product', 'unknown_unit',"
                "  'non_integer_discrete_quantity')"
                " GROUP BY i.code, i.column_name, i.raw_value"
                " ORDER BY n DESC, i.code, i.raw_value LIMIT :n"
            ),
            params,
        )
        return [
            UnresolvedReference(
                r.code,
                r.column_name,
                r.raw_value,
                r.n,
                r.first_line,
                tuple(sorted(r.batches, key=str)),
            )
            for r in rows
        ]

    def observed_extent(self, store_id: UUID, as_of: datetime) -> tuple[date, date] | None:
        row = self._conn.execute(
            text(
                "SELECT min(o.business_date) AS first_day, max(o.business_date) AS last_day"
                " FROM ingestion.sales_observation o"
                " WHERE o.tenant_id = :tenant AND o.store_id = :store"
                f" AND o.batch_id IN ({_ACTIVE_AS_OF})"
            ),
            self._params(store=store_id, as_of=as_of),
        ).one()
        if row.first_day is None:
            return None
        return row.first_day, row.last_day

    def coverage_records_as_of(
        self, store_id: UUID, start: date, end: date, as_of: datetime
    ) -> list[CoverageRecord]:
        rows = self._conn.execute(
            text(
                "SELECT c.id, c.batch_id, c.store_id, c.start_date, c.end_date, c.recorded_at"
                " FROM ingestion.coverage_record c"
                " WHERE c.tenant_id = :tenant AND c.store_id = :store"
                " AND c.start_date <= :end AND c.end_date >= :start"
                f" AND c.batch_id IN ({_ACTIVE_AS_OF}) ORDER BY c.start_date, c.recorded_at"
            ),
            self._params(store=store_id, start=start, end=end, as_of=as_of),
        )
        return [
            CoverageRecord(r.id, r.batch_id, r.store_id, r.start_date, r.end_date, r.recorded_at)
            for r in rows
        ]

    def batch_rollup_as_of(self, store_id: UUID, as_of: datetime) -> list[BatchRollupRow]:
        rows = self._conn.execute(
            text(
                "SELECT b.id AS batch_id, b.dataset_kind, b.origin, b.committed_at,"
                " v.rows_total, v.rows_accepted, v.rows_rejected, v.rows_with_warnings,"
                " COALESCE((v.profile->>'duplicate_key_groups')::int, 0) AS duplicate_groups,"
                " COALESCE(v.profile->'issues_by_code', '{}'::jsonb) AS issues_by_code"
                " FROM ingestion.import_batch b JOIN ingestion.validation_run v"
                "  ON v.tenant_id = b.tenant_id AND v.batch_id = b.id"
                "  AND v.run_number = b.latest_run"
                " WHERE b.tenant_id = :tenant AND b.store_id = :store"
                f" AND b.id IN ({_ACTIVE_AS_OF}) ORDER BY b.committed_at, b.id"
            ),
            self._params(store=store_id, as_of=as_of),
        )
        return [
            BatchRollupRow(
                r.batch_id,
                r.dataset_kind,
                r.origin,
                r.committed_at,
                r.rows_total,
                r.rows_accepted,
                r.rows_rejected,
                r.rows_with_warnings,
                r.duplicate_groups,
                {k: int(v) for k, v in dict(r.issues_by_code).items()},
            )
            for r in rows
        ]

    def count_pending_batches(self, store_id: UUID) -> int:
        return int(
            self._conn.execute(
                text(
                    "SELECT count(*) FROM ingestion.import_batch WHERE tenant_id = :tenant"
                    " AND store_id = :store AND state IN ('uploaded', 'validated')"
                ),
                self._params(store=store_id),
            ).scalar_one()
        )

    # ---------------------------------------------------------------- commit writes
    def add_sales(self, batch: ImportBatch, rows: Sequence[SalesCandidate], at: datetime) -> None:
        payload = [
            {
                "id": uuid4(),
                "tenant_id": self._t,
                "store_id": batch.store_id,
                "product_id": r.product_id,
                "batch_id": batch.id,
                "raw_row_id": raw_row_id(batch.id, r.line_number),
                "business_date": r.business_date,
                "granularity": r.granularity,
                "sold_at": r.sold_at,
                "line_id": r.line_id,
                "source_quantity": r.source_quantity,
                "source_unit": r.source_unit,
                "quantity_base_qty": r.quantity_base_qty,
                "revenue_minor": r.revenue_minor,
                "unit_price_minor": r.unit_price_minor,
                "currency": r.currency,
                "value_kind": "observed",
                "recorded_at": at,
            }
            for r in rows
        ]
        for chunk in _chunks(payload):
            self._conn.execute(insert(sales_observation), chunk)

    def add_inventory(
        self, batch: ImportBatch, rows: Sequence[InventoryCandidate], at: datetime
    ) -> None:
        payload = [
            {
                "id": uuid4(),
                "tenant_id": self._t,
                "store_id": batch.store_id,
                "product_id": r.product_id,
                "batch_id": batch.id,
                "raw_row_id": raw_row_id(batch.id, r.line_number),
                "observed_at": r.observed_at,
                "business_date": r.business_date,
                "source_quantity": r.source_quantity,
                "source_unit": r.source_unit,
                "on_hand_base_qty": r.on_hand_base_qty,
                "value_kind": "observed",
                "recorded_at": at,
            }
            for r in rows
        ]
        for chunk in _chunks(payload):
            self._conn.execute(insert(inventory_snapshot), chunk)

    def add_coverage(self, r: CoverageRecord) -> None:
        self._conn.execute(
            insert(coverage_record).values(
                id=r.id,
                tenant_id=self._t,
                store_id=r.store_id,
                batch_id=r.batch_id,
                scope="all_products",
                start_date=r.start_date,
                end_date=r.end_date,
                recorded_at=r.recorded_at,
            )
        )

    def add_retraction(self, batch_id: UUID, reason: str, by: str, at: datetime) -> None:
        self._conn.execute(
            insert(batch_retraction).values(
                id=uuid4(),
                tenant_id=self._t,
                batch_id=batch_id,
                reason=reason,
                retracted_by=by,
                recorded_at=at,
            )
        )

    # ---------------------------------------------------------------- reads as of K
    def sales_aggregates(
        self, store_id: UUID, product_ids: Sequence[UUID], start: date, end: date, as_of: datetime
    ) -> list[SalesAggregate]:
        rows = self._conn.execute(
            text(
                "SELECT o.product_id, o.business_date, sum(o.quantity_base_qty) AS qty,"
                " count(*) AS n, bool_or(o.granularity = 'daily') AS has_daily,"
                " array_agg(DISTINCT o.batch_id) AS batches"
                " FROM ingestion.sales_observation o"
                " WHERE o.tenant_id = :tenant AND o.store_id = :store"
                " AND o.product_id = ANY(:products) AND o.business_date BETWEEN :start AND :end"
                f" AND o.batch_id IN ({_ACTIVE_AS_OF}) GROUP BY 1, 2"
            ),
            self._params(
                store=store_id, products=list(product_ids), start=start, end=end, as_of=as_of
            ),
        )
        return [
            SalesAggregate(
                r.product_id,
                r.business_date,
                r.qty,
                r.n,
                r.has_daily,
                tuple(sorted(r.batches, key=str)),
            )
            for r in rows
        ]

    def coverage_as_of(
        self, store_id: UUID, start: date, end: date, as_of: datetime
    ) -> list[tuple[date, date]]:
        rows = self._conn.execute(
            text(
                "SELECT c.start_date, c.end_date FROM ingestion.coverage_record c"
                " WHERE c.tenant_id = :tenant AND c.store_id = :store"
                " AND c.start_date <= :end AND c.end_date >= :start"
                f" AND c.batch_id IN ({_ACTIVE_AS_OF})"
            ),
            self._params(store=store_id, start=start, end=end, as_of=as_of),
        )
        return [(r.start_date, r.end_date) for r in rows]

    def coverage_batches_as_of(
        self, store_id: UUID, start: date, end: date, as_of: datetime
    ) -> list[tuple[date, date, UUID]]:
        rows = self._conn.execute(
            text(
                "SELECT c.start_date, c.end_date, c.batch_id FROM ingestion.coverage_record c"
                " WHERE c.tenant_id = :tenant AND c.store_id = :store"
                " AND c.start_date <= :end AND c.end_date >= :start"
                f" AND c.batch_id IN ({_ACTIVE_AS_OF})"
            ),
            self._params(store=store_id, start=start, end=end, as_of=as_of),
        )
        return [(r.start_date, r.end_date, r.batch_id) for r in rows]

    def inventory_evidence(
        self, store_id: UUID, product_ids: Sequence[UUID], start: date, end: date, as_of: datetime
    ) -> list[InventoryEvidence]:
        rows = self._conn.execute(
            text(
                "SELECT o.product_id, o.business_date, count(*) AS n,"
                " count(*) FILTER (WHERE o.on_hand_base_qty = 0) AS zeros"
                " FROM ingestion.inventory_snapshot o"
                " WHERE o.tenant_id = :tenant AND o.store_id = :store"
                " AND o.product_id = ANY(:products) AND o.business_date BETWEEN :start AND :end"
                f" AND o.batch_id IN ({_ACTIVE_AS_OF}) GROUP BY 1, 2"
            ),
            self._params(
                store=store_id, products=list(product_ids), start=start, end=end, as_of=as_of
            ),
        )
        return [InventoryEvidence(r.product_id, r.business_date, r.n, r.zeros) for r in rows]

    def exposure_evidence(
        self, store_id: UUID, product_ids: Sequence[UUID], up_to: date, as_of: datetime
    ) -> list[ExposureFacts]:
        """First positive sale and first positive stock count per product, over all history."""
        params = self._params(store=store_id, products=list(product_ids), up_to=up_to, as_of=as_of)
        sales: dict[UUID, date] = {
            r[0]: r[1]
            for r in self._conn.execute(
                text(
                    "SELECT o.product_id, min(o.business_date) FROM ingestion.sales_observation o"
                    " WHERE o.tenant_id = :tenant AND o.store_id = :store"
                    " AND o.product_id = ANY(:products) AND o.business_date <= :up_to"
                    " AND o.quantity_base_qty > 0"
                    f" AND o.batch_id IN ({_ACTIVE_AS_OF}) GROUP BY 1"
                ),
                params,
            )
        }
        stock: dict[UUID, date] = {
            r[0]: r[1]
            for r in self._conn.execute(
                text(
                    "SELECT o.product_id, min(o.business_date) FROM ingestion.inventory_snapshot o"
                    " WHERE o.tenant_id = :tenant AND o.store_id = :store"
                    " AND o.product_id = ANY(:products) AND o.business_date <= :up_to"
                    " AND o.on_hand_base_qty > 0"
                    f" AND o.batch_id IN ({_ACTIVE_AS_OF}) GROUP BY 1"
                ),
                params,
            )
        }
        return [ExposureFacts(p, sales.get(p), stock.get(p)) for p in dict.fromkeys(product_ids)]

    def trace(self, observation_id: UUID) -> TraceRecord | None:
        found: tuple[str, Any] | None = None
        for name, table in (("sales", sales_observation), ("inventory", inventory_snapshot)):
            row = self._conn.execute(
                select(table).where(table.c.tenant_id == self._t, table.c.id == observation_id)
            ).first()
            if row is not None:
                found = (name, row)
                break
        if found is None:
            return None
        kind, row = found
        obs = dict(row._mapping)
        joined = self._conn.execute(
            text(
                "SELECT r.line_number, r.cells, b.state, b.id AS batch_id, p.id AS profile_id,"
                " p.name, p.version, p.spec_sha256, f.content_sha256"
                " FROM ingestion.raw_row r"
                " JOIN ingestion.import_batch b ON b.id = r.batch_id AND b.tenant_id = r.tenant_id"
                " JOIN ingestion.mapping_profile p ON p.id = b.profile_id"
                " JOIN ingestion.source_file f ON f.id = b.source_file_id"
                " WHERE r.tenant_id = :tenant AND r.id = :raw"
            ),
            self._params(raw=obs["raw_row_id"]),
        ).one()
        observation = {
            k: (
                decimal_str(v)
                if isinstance(v, Decimal)
                else str(v)
                if v is not None and not isinstance(v, int | str)
                else v
            )
            for k, v in obs.items()
            if k != "tenant_id"
        }
        return TraceRecord(
            observation_id=observation_id,
            observation_kind=kind,
            observation=observation,
            raw_row_id=obs["raw_row_id"],
            line_number=joined.line_number,
            cells=tuple(joined.cells),
            header=None,
            batch_id=joined.batch_id,
            batch_state=BatchState(joined.state),
            profile_id=joined.profile_id,
            profile_name=joined.name,
            profile_version=joined.version,
            profile_sha256=joined.spec_sha256,
            source_file_sha256=joined.content_sha256,
        )
