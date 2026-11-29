"""Public interface of the ingestion module (framework-free).

Downstream modules (forecasting, evaluation) will read observations only
through ``daily_sales`` with an explicit knowledge time ``as_of``.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, BinaryIO, Protocol
from uuid import UUID, uuid5

from memreda.ingestion.domain.coverage import CoverageClaim, CoverageRejected, check_coverage_claim
from memreda.ingestion.domain.csv_reader import Limits, read_header
from memreda.ingestion.domain.daily_sales import (
    CensoringFlag,
    DailySalesEntry,
    DailySalesStatus,
    InventoryEvidence,
    SalesAggregate,
    fold_daily_sales,
)
from memreda.ingestion.domain.history import HistoryEvent, RunFacts, build_events
from memreda.ingestion.domain.issues import (
    CONFLICT_CODES,
    ISSUE_INFO,
    FileLevelError,
    Issue,
    IssueCode,
    IssueInfo,
    Severity,
    issue_level,
    severity_of,
)
from memreda.ingestion.domain.profile import DatasetKind, MappingProfileSpec, parse_profile
from memreda.ingestion.domain.quality import (
    CensoredDay,
    Limitation,
    ProductQuality,
    QualityAccumulator,
    QualityTotals,
    limitations,
)
from memreda.ingestion.domain.validation import (
    ActiveIndex,
    EvaluationResult,
    InventoryCandidate,
    RowOutcome,
    SalesCandidate,
    evaluate,
)

__all__ = [
    "CONFLICT_CODES",
    "ISSUE_INFO",
    "ActiveIndex",
    "BatchDetail",
    "BatchOrigin",
    "BatchRollupRow",
    "BatchState",
    "BatchSummary",
    "CensoredDay",
    "CensoringFlag",
    "CoverageClaim",
    "CoverageRecord",
    "CoverageRejected",
    "DailySalesEntry",
    "DailySalesStatus",
    "DatasetKind",
    "EvaluationResult",
    "ExposureFacts",
    "FileLevelError",
    "HistoryEvent",
    "ImportBatch",
    "IngestionRepository",
    "InventoryCandidate",
    "InventoryEvidence",
    "Issue",
    "IssueCode",
    "IssueInfo",
    "Limitation",
    "Limits",
    "MappingProfile",
    "MappingProfileSpec",
    "ObjectStore",
    "ProductQuality",
    "QualityAccumulator",
    "QualityTotals",
    "RetractionRecord",
    "RowIssueRecord",
    "RowOutcome",
    "RunFacts",
    "RunSummary",
    "SalesAggregate",
    "SalesCandidate",
    "Severity",
    "SourceFile",
    "TraceRecord",
    "UnresolvedReference",
    "ValidationRun",
    "build_events",
    "check_coverage_claim",
    "evaluate",
    "fold_daily_sales",
    "issue_level",
    "limitations",
    "parse_profile",
    "raw_row_id",
    "read_header",
    "severity_of",
]

_RAW_ROW_NAMESPACE = UUID("6f0c0a52-6a8e-4c43-9b8f-6b5f3e2c1d00")


def raw_row_id(batch_id: UUID, line_number: int) -> UUID:
    """Deterministic RawRow id, so commit can reference rows without a lookup."""
    return uuid5(_RAW_ROW_NAMESPACE, f"{batch_id}:{line_number}")


class BatchState(StrEnum):
    UPLOADED = "uploaded"
    VALIDATED = "validated"
    COMMITTED = "committed"
    REJECTED = "rejected"
    RETRACTED = "retracted"
    FAILED = "failed"


BatchOrigin = str  # "upload" (a person uploaded it) or "seed" (the demo seeder)
ORIGIN_UPLOAD = "upload"
ORIGIN_SEED = "seed"

LIVE_STATES = frozenset({BatchState.UPLOADED, BatchState.VALIDATED, BatchState.COMMITTED})


@dataclass(frozen=True, slots=True)
class SourceFile:
    id: UUID
    tenant_id: UUID
    content_sha256: str
    byte_size: int
    storage_key: str
    created_by: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MappingProfile:
    id: UUID
    tenant_id: UUID
    name: str
    version: int
    spec: MappingProfileSpec
    spec_sha256: str
    created_by: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ImportBatch:
    id: UUID
    tenant_id: UUID
    store_id: UUID
    source_file_id: UUID
    profile_id: UUID
    dataset_kind: DatasetKind
    original_filename: str | None
    media_type: str
    state: BatchState
    latest_run: int
    created_by: str
    created_at: datetime
    updated_at: datetime
    committed_at: datetime | None = None
    committed_by: str | None = None
    failure_code: str | None = None
    origin: str = ORIGIN_UPLOAD


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_number: int
    outcome: str
    rows_total: int
    rows_accepted: int
    rows_rejected: int
    rows_with_warnings: int
    result_sha256: str | None
    created_by: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RetractionRecord:
    reason: str
    retracted_by: str
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class BatchSummary:
    """A batch with the facts a list or history screen needs, in one query."""

    batch: ImportBatch
    source_sha256: str
    source_byte_size: int
    profile_name: str
    profile_version: int
    profile_spec_sha256: str
    latest_run: RunSummary | None
    retraction: RetractionRecord | None


@dataclass(frozen=True, slots=True)
class BatchDetail:
    summary: BatchSummary
    runs: list[ValidationRun]


@dataclass(frozen=True, slots=True)
class UnresolvedReference:
    """A value in a not-yet-committed batch that the catalog could not resolve."""

    code: str
    column: str | None
    raw_value: str | None
    occurrences: int
    first_line: int | None
    batch_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class BatchRollupRow:
    """One committed batch's reviewed validation counts (for the quality screen)."""

    batch_id: UUID
    dataset_kind: str
    origin: str
    committed_at: datetime
    rows_total: int
    rows_accepted: int
    rows_rejected: int
    rows_with_warnings: int
    duplicate_key_groups: int
    issues_by_code: dict[str, int]


@dataclass(frozen=True, slots=True)
class ValidationRun:
    batch_id: UUID
    run_number: int
    outcome: str  # "validated" | "failed"
    rows_total: int
    rows_accepted: int
    rows_rejected: int
    rows_with_warnings: int
    result_sha256: str | None
    profile: dict[str, Any]
    created_by: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RowIssueRecord:
    ordinal: int
    issue: Issue


@dataclass(frozen=True, slots=True)
class CoverageRecord:
    id: UUID
    batch_id: UUID
    store_id: UUID
    start_date: date
    end_date: date
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class ExposureFacts:
    """Earliest evidence that a product was on sale at a store, as of a knowledge time.

    ``first_positive_sale`` and ``first_positive_stock`` are the earliest business dates, at or
    before a cutoff, with a sale above zero or an on-hand count above zero in an active batch.
    Each is an upper bound on when the product started selling; neither is a listing date
    (none exists). ``None`` means no such evidence (oracle-forecasting design 3.3).
    """

    product_id: UUID
    first_positive_sale: date | None
    first_positive_stock: date | None


@dataclass(frozen=True, slots=True)
class TraceRecord:
    observation_id: UUID
    observation_kind: str  # "sales" | "inventory"
    observation: dict[str, Any]
    raw_row_id: UUID
    line_number: int
    cells: tuple[str, ...]
    header: tuple[str, ...] | None
    batch_id: UUID
    batch_state: BatchState
    profile_id: UUID
    profile_name: str
    profile_version: int
    profile_sha256: str
    source_file_sha256: str


class ObjectStore(Protocol):
    """Immutable, content-addressed byte storage (invariant I-D1)."""

    def put_file(self, key: str, source: Path) -> None:
        """Store ``source`` under ``key``. A key that exists is left untouched."""
        ...

    def open(self, key: str) -> AbstractContextManager[BinaryIO]: ...


class IngestionRepository(Protocol):
    """Bound to one tenant and one open transaction."""

    # source files and profiles
    def find_source_file(self, content_sha256: str) -> SourceFile | None: ...
    def add_source_file(self, source_file: SourceFile) -> SourceFile:
        """Insert, or return the existing file with the same hash."""
        ...

    def get_source_file(self, source_file_id: UUID) -> SourceFile | None: ...
    def add_profile(self, profile: MappingProfile) -> None: ...
    def latest_profile_version(self, name: str) -> int | None: ...
    def get_profile(self, profile_id: UUID) -> MappingProfile | None: ...

    # batches
    def add_batch(self, batch: ImportBatch) -> None: ...
    def get_batch(self, batch_id: UUID, *, for_update: bool = False) -> ImportBatch | None: ...
    def find_live_batch(
        self, store_id: UUID, source_file_id: UUID, profile_id: UUID
    ) -> ImportBatch | None: ...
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
        """Compare-and-set the batch state; raises ``TransactionConflict`` if it moved."""
        ...

    # validation output
    def has_raw_rows(self, batch_id: UUID) -> bool: ...
    def add_raw_rows(self, batch_id: UUID, rows: Sequence[tuple[int, tuple[str, ...]]]) -> None: ...
    def add_validation_run(self, run: ValidationRun) -> None: ...
    def get_validation_run(self, batch_id: UUID, run_number: int) -> ValidationRun | None: ...
    def add_issues(
        self, batch_id: UUID, run_number: int, issues: Sequence[RowIssueRecord]
    ) -> None: ...
    def list_issues(
        self,
        batch_id: UUID,
        run_number: int,
        *,
        severity: Severity | None,
        code: str | None,
        after: int | None,
        limit: int,
    ) -> list[RowIssueRecord]: ...

    # read models for lists, history and quality screens
    def list_batch_summaries(
        self,
        *,
        store_id: UUID | None,
        states: Sequence[BatchState] | None,
        before: tuple[datetime, UUID] | None,
        limit: int,
    ) -> list[BatchSummary]: ...
    def get_batch_summary(self, batch_id: UUID) -> BatchSummary | None: ...
    def list_validation_runs(self, batch_id: UUID) -> list[ValidationRun]: ...
    def get_raw_row(self, batch_id: UUID, line_number: int) -> tuple[str, ...] | None: ...
    def list_profiles(
        self, *, kind: DatasetKind | None, latest_only: bool
    ) -> list[MappingProfile]: ...
    def unresolved_references(
        self, store_id: UUID | None, limit: int
    ) -> list[UnresolvedReference]: ...
    def observed_extent(self, store_id: UUID, as_of: datetime) -> tuple[date, date] | None: ...
    def coverage_records_as_of(
        self, store_id: UUID, start: date, end: date, as_of: datetime
    ) -> list[CoverageRecord]: ...
    def batch_rollup_as_of(self, store_id: UUID, as_of: datetime) -> list[BatchRollupRow]: ...
    def count_pending_batches(self, store_id: UUID) -> int: ...

    # commit, retraction, and committed-data checks
    def lock_store(self, store_id: UUID, *, exclusive: bool) -> None: ...
    def last_knowledge_time(self, store_id: UUID) -> datetime | None: ...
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
        """Currently committed data of other batches that a new row could conflict with."""
        ...

    def active_coverage(
        self, store_id: UUID, start: date, end: date, exclude_batch: UUID
    ) -> list[tuple[date, date]]: ...
    def sales_dates_of_other_batches(
        self, store_id: UUID, start: date, end: date, exclude_batch: UUID
    ) -> set[date]: ...
    def add_sales(
        self, batch: ImportBatch, rows: Sequence[SalesCandidate], at: datetime
    ) -> None: ...
    def add_inventory(
        self, batch: ImportBatch, rows: Sequence[InventoryCandidate], at: datetime
    ) -> None: ...
    def add_coverage(self, record: CoverageRecord) -> None: ...
    def add_retraction(self, batch_id: UUID, reason: str, by: str, at: datetime) -> None: ...

    # reads as of a knowledge time
    def sales_aggregates(
        self, store_id: UUID, product_ids: Sequence[UUID], start: date, end: date, as_of: datetime
    ) -> list[SalesAggregate]: ...
    def coverage_as_of(
        self, store_id: UUID, start: date, end: date, as_of: datetime
    ) -> list[tuple[date, date]]: ...
    def coverage_batches_as_of(
        self, store_id: UUID, start: date, end: date, as_of: datetime
    ) -> list[tuple[date, date, UUID]]: ...
    def inventory_evidence(
        self, store_id: UUID, product_ids: Sequence[UUID], start: date, end: date, as_of: datetime
    ) -> list[InventoryEvidence]: ...
    def exposure_evidence(
        self, store_id: UUID, product_ids: Sequence[UUID], up_to: date, as_of: datetime
    ) -> list[ExposureFacts]: ...
    def trace(self, observation_id: UUID) -> TraceRecord | None: ...
