"""Ingestion use cases: profiles, upload, validate, commit, reject, retract, reads.

Every state-changing call is one unit of work. Validation and commit run the
same pure, deterministic pipeline (``ingestion.api.evaluate``) over the
immutable stored file; commit recomputes under the store lock and refuses if
the result differs from the validation run the analyst reviewed.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from memreda.application.common import (
    READ_ROLES,
    WRITE_ROLES,
    Conflict,
    Invalid,
    NotFound,
    page_size,
    require_roles,
    resolve_knowledge_time,
)
from memreda.application.unit_of_work import IngestionPorts, UnitOfWork
from memreda.catalog.api import CatalogSnapshot, Store
from memreda.core.clock import Clock
from memreda.core.errors import DomainError
from memreda.core.identity import Actor
from memreda.ingestion.api import (
    CONFLICT_CODES,
    ORIGIN_UPLOAD,
    ActiveIndex,
    BatchDetail,
    BatchState,
    BatchSummary,
    CoverageClaim,
    CoverageRecord,
    DailySalesEntry,
    DatasetKind,
    EvaluationResult,
    FileLevelError,
    HistoryEvent,
    ImportBatch,
    InventoryCandidate,
    Issue,
    Limits,
    MappingProfile,
    RowIssueRecord,
    RowOutcome,
    RunFacts,
    SalesCandidate,
    Severity,
    SourceFile,
    TraceRecord,
    UnresolvedReference,
    ValidationRun,
    build_events,
    check_coverage_claim,
    evaluate,
    fold_daily_sales,
    parse_profile,
    read_header,
)

logger = logging.getLogger("memreda.ingestion")

ALLOWED_MEDIA_TYPES = frozenset({"text/csv", "application/vnd.ms-excel", "text/plain"})
MAX_QUERY_DAYS = 366
MAX_QUERY_PRODUCTS = 100
FLUSH_EVERY = 2_000
_PROFILE_CODES = ("required_field_unmapped", "invalid_mapping", "invalid_date_format")
_KNOWLEDGE_TICK = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class StagedUpload:
    """An upload already streamed to local disk and hashed by the web layer."""

    path: Path
    content_sha256: str
    byte_size: int
    media_type: str
    original_filename: str | None


@dataclass(frozen=True, slots=True)
class BatchView:
    batch: ImportBatch
    run: ValidationRun | None


@dataclass(frozen=True, slots=True)
class CommitResult:
    batch: ImportBatch
    observations_created: int
    coverage: CoverageRecord | None
    coverage_dates_without_rows: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class BatchHistory:
    """A batch with its validation runs and its events in time order."""

    detail: BatchDetail
    events: list[HistoryEvent]


@dataclass(frozen=True, slots=True)
class BatchPage:
    items: list[BatchSummary]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class RawRowView:
    line_number: int
    header: tuple[str, ...] | None
    cells: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DailySalesResult:
    as_of: datetime
    entries: list[DailySalesEntry]


class InvalidBatchState(DomainError):
    def __init__(self, state: BatchState, allowed: Sequence[BatchState]) -> None:
        super().__init__(
            "invalid_batch_state",
            409,
            "Batch is not in a state that allows this action",
            current_state=state.value,
            allowed_states=[s.value for s in allowed],
        )


class StorageUnavailable(DomainError):
    def __init__(self) -> None:
        super().__init__("storage_unavailable", 503, "File storage unavailable", retryable=True)


def _profile_error(exc: ValidationError) -> Invalid:
    messages = [str(e.get("msg", "")) for e in exc.errors()]
    errors = [
        {"loc": [str(p) for p in e.get("loc", ())], "msg": m}
        for e, m in zip(exc.errors(), messages, strict=True)
    ]
    text = " ".join(messages)
    code = next((c for c in _PROFILE_CODES if c in text), "invalid_profile")
    return Invalid(code, "The mapping profile is invalid", errors=errors)


def _clean_filename(name: str | None) -> str | None:
    if name is None:
        return None
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[:255]
    return cleaned or None


class _Sink:
    """Buffers raw rows, issues and candidates and writes them in chunks."""

    def __init__(
        self,
        *,
        write_raw: Callable[[list[tuple[int, tuple[str, ...]]]], None] | None,
        write_issues: Callable[[list[RowIssueRecord]], None] | None,
        write_sales: Callable[[list[SalesCandidate]], None] | None,
        write_inventory: Callable[[list[InventoryCandidate]], None] | None,
    ) -> None:
        self._write_raw = write_raw
        self._write_issues = write_issues
        self._write_sales = write_sales
        self._write_inventory = write_inventory
        self.raw: list[tuple[int, tuple[str, ...]]] = []
        self.issues: list[RowIssueRecord] = []
        self.sales: list[SalesCandidate] = []
        self.inventory: list[InventoryCandidate] = []
        self.ordinal = 0

    def _issue(self, issue: Issue) -> None:
        if self._write_issues is not None:
            self.ordinal += 1
            self.issues.append(RowIssueRecord(self.ordinal, issue))

    def row(self, outcome: RowOutcome) -> None:
        if self._write_raw is not None:
            self.raw.append((outcome.record.line_number, outcome.record.cells))
        for issue in outcome.issues:
            self._issue(issue)
        c = outcome.candidate
        if isinstance(c, SalesCandidate) and self._write_sales is not None:
            self.sales.append(c)
        elif isinstance(c, InventoryCandidate) and self._write_inventory is not None:
            self.inventory.append(c)
        self._flush_if_full()

    def blank(self, issue: Issue) -> None:
        self._issue(issue)
        self._flush_if_full()

    def _flush_if_full(self) -> None:
        # Every buffer is bounded by FLUSH_EVERY, whichever event filled it.
        if (
            max(len(self.raw), len(self.issues), len(self.sales), len(self.inventory))
            >= FLUSH_EVERY
        ):
            self.flush()

    def flush(self) -> None:
        # Raw rows first: observations reference them by foreign key.
        for buffer, write in (
            (self.raw, self._write_raw),
            (self.issues, self._write_issues),
            (self.sales, self._write_sales),
            (self.inventory, self._write_inventory),
        ):
            if buffer and write is not None:
                write(list(buffer))  # type: ignore[arg-type]
                buffer.clear()


class IngestionService:
    def __init__(
        self,
        uow: UnitOfWork[IngestionPorts],
        clock: Clock,
        limits: Limits,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self.limits = limits
        self._new_id = new_id

    # ---------------------------------------------------------------- profiles
    def create_profile(self, actor: Actor, name: str, spec: dict[str, object]) -> MappingProfile:
        require_roles(actor, WRITE_ROLES)
        clean = " ".join(name.split())
        if not 1 <= len(clean) <= 100:
            raise Invalid("invalid_profile_name", "Profile name must be 1-100 characters")
        try:
            parsed = parse_profile(dict(spec))
        except ValidationError as exc:
            raise _profile_error(exc) from None
        with self._uow.transaction(actor.tenant_id) as tx:
            version = (tx.ingestion.latest_profile_version(clean) or 0) + 1
            profile = MappingProfile(
                id=self._new_id(),
                tenant_id=actor.tenant_id,
                name=clean,
                version=version,
                spec=parsed,
                spec_sha256=parsed.sha256(),
                created_by=actor.subject,
                created_at=self._clock.now(),
            )
            tx.ingestion.add_profile(profile)
        return profile

    def get_profile(self, actor: Actor, profile_id: UUID) -> MappingProfile:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            profile = tx.ingestion.get_profile(profile_id)
        if profile is None:
            raise NotFound("mapping_profile")
        return profile

    # ---------------------------------------------------------------- upload
    def upload(
        self,
        actor: Actor,
        store_id: UUID,
        profile_id: UUID,
        staged: StagedUpload,
        origin: str = ORIGIN_UPLOAD,
    ) -> ImportBatch:
        require_roles(actor, WRITE_ROLES)
        if staged.media_type not in ALLOWED_MEDIA_TYPES:
            raise DomainError("unsupported_media_type", 415, "Unsupported media type")
        if staged.byte_size == 0:
            raise Invalid("empty_file", "The uploaded file is empty")
        if staged.byte_size > self.limits.max_file_bytes:
            raise DomainError(
                "file_too_large", 413, "File too large", limit_bytes=self.limits.max_file_bytes
            )
        now = self._clock.now()
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_store(store_id) is None:
                raise NotFound("store")
            profile = tx.ingestion.get_profile(profile_id)
            if profile is None:
                raise NotFound("mapping_profile")
            source = tx.ingestion.find_source_file(staged.content_sha256)
            if source is None:
                key = f"{actor.tenant_id}/{staged.content_sha256}"
                try:
                    tx.objects.put_file(key, staged.path)
                except OSError:
                    raise StorageUnavailable() from None
                source = tx.ingestion.add_source_file(
                    SourceFile(
                        self._new_id(),
                        actor.tenant_id,
                        staged.content_sha256,
                        staged.byte_size,
                        key,
                        actor.subject,
                        now,
                    )
                )
            live = tx.ingestion.find_live_batch(store_id, source.id, profile.id)
            if live is not None:
                raise Conflict(
                    "duplicate_import",
                    "This file was already imported with this profile for this store",
                    existing_batch_id=str(live.id),
                    existing_state=live.state.value,
                )
            batch = ImportBatch(
                id=self._new_id(),
                tenant_id=actor.tenant_id,
                store_id=store_id,
                source_file_id=source.id,
                profile_id=profile.id,
                dataset_kind=profile.spec.dataset_kind,
                original_filename=_clean_filename(staged.original_filename),
                media_type=staged.media_type,
                state=BatchState.UPLOADED,
                latest_run=0,
                created_by=actor.subject,
                created_at=now,
                updated_at=now,
                origin=origin,
            )
            tx.ingestion.add_batch(batch)
        return batch

    # ---------------------------------------------------------------- shared pipeline
    def _context(
        self, tx: IngestionPorts, batch: ImportBatch
    ) -> tuple[MappingProfile, Store, SourceFile, CatalogSnapshot]:
        profile = tx.ingestion.get_profile(batch.profile_id)
        store = tx.catalog.get_store(batch.store_id)
        source = tx.ingestion.get_source_file(batch.source_file_id)
        if profile is None or store is None or source is None:
            raise DomainError("batch_references_missing", 500, "Batch references are missing")
        return profile, store, source, tx.catalog.snapshot()

    def _evaluate(
        self,
        tx: IngestionPorts,
        batch: ImportBatch,
        sink: _Sink,
        now: datetime,
    ) -> EvaluationResult:
        profile, store, source, snapshot = self._context(tx, batch)
        spec = profile.spec
        self._verify_source_bytes(tx, source)

        def open_stream() -> AbstractContextManager[BinaryIO]:
            return tx.objects.open(source.storage_key)

        def load_active(start: date | None, end: date | None) -> ActiveIndex:
            if start is None or end is None:
                return ActiveIndex()
            return tx.ingestion.active_index(
                batch.store_id,
                start,
                end,
                batch.id,
                kind=spec.dataset_kind,
                with_line_ids=bool(spec.line_id_columns),
            )

        result = evaluate(
            open_stream=open_stream,
            spec=spec,
            catalog=snapshot,
            store_tz=ZoneInfo(store.timezone),
            now=now,
            limits=self.limits,
            load_active=load_active,
            on_row=sink.row,
            on_blank=sink.blank,
        )
        sink.flush()
        return result

    def _verify_source_bytes(self, tx: IngestionPorts, source: SourceFile) -> None:
        """Re-hash the stored bytes and compare with ``content_sha256`` (I-D1).

        File permissions are an accident guard, not immutability: anyone with
        write access to the object store (or its volume) could change a file. This
        check makes that visible before any data derived from the file is used.
        """
        digest = hashlib.sha256()
        with tx.objects.open(source.storage_key) as stream:
            while chunk := stream.read(1 << 20):
                digest.update(chunk)
        if digest.hexdigest() != source.content_sha256:
            logger.error("stored source file failed its integrity check: %s", source.id)
            raise DomainError(
                "source_file_integrity_failure",
                500,
                "Stored file does not match its recorded hash",
                source_file_id=str(source.id),
            )

    def _locked_batch(
        self, tx: IngestionPorts, batch_id: UUID, allowed: Sequence[BatchState]
    ) -> ImportBatch:
        batch = tx.ingestion.get_batch(batch_id, for_update=True)
        if batch is None:
            raise NotFound("import_batch")
        if batch.state not in allowed:
            raise InvalidBatchState(batch.state, allowed)
        return batch

    def _knowledge_time(self, tx: IngestionPorts, store_id: UUID) -> datetime:
        """The logical ingestion time (``recorded_at``) of a commit or retraction.

        Called while holding the store's exclusive lock, so values are strictly
        increasing per store. If the clock has not moved past the store's last
        knowledge time (same microsecond, or the clock stepped backwards) the next
        value is ``last + 1 microsecond``. See ADR 0004, "Knowledge time".
        """
        now = self._clock.now()
        last = tx.ingestion.last_knowledge_time(store_id)
        if last is None or now > last:
            return now
        if now < last:
            logger.warning("clock is behind the store's last knowledge time; using last + 1us")
        return last + _KNOWLEDGE_TICK

    # ---------------------------------------------------------------- validate
    def validate(self, actor: Actor, batch_id: UUID) -> BatchView:
        require_roles(actor, WRITE_ROLES)
        now = self._clock.now()
        with self._uow.transaction(actor.tenant_id) as tx:
            batch = self._locked_batch(tx, batch_id, (BatchState.UPLOADED, BatchState.VALIDATED))
            run_number = batch.latest_run + 1
            first_run = not tx.ingestion.has_raw_rows(batch.id)
            ing = tx.ingestion
            sink = _Sink(
                write_raw=(lambda rows: ing.add_raw_rows(batch.id, rows)) if first_run else None,
                write_issues=lambda issues: ing.add_issues(batch.id, run_number, issues),
                write_sales=None,
                write_inventory=None,
            )
            try:
                result = self._evaluate(tx, batch, sink, now)
            except FileLevelError as exc:
                ing.add_issues(batch.id, run_number, [RowIssueRecord(1, exc.as_issue())])
                run = ValidationRun(
                    batch.id,
                    run_number,
                    "failed",
                    0,
                    0,
                    0,
                    0,
                    None,
                    {
                        "failure_code": exc.code.value,
                        "message": exc.message,
                        "details": exc.details,
                    },
                    actor.subject,
                    now,
                )
                ing.add_validation_run(run)
                ing.transition(
                    batch.id,
                    batch.state,
                    BatchState.FAILED,
                    now,
                    latest_run=run_number,
                    failure_code=exc.code.value,
                )
                updated = ing.get_batch(batch.id)
                assert updated is not None  # noqa: S101
                return BatchView(updated, run)
            p = result.profile
            run = ValidationRun(
                batch.id,
                run_number,
                "validated",
                p.rows_total,
                p.rows_accepted,
                p.rows_rejected,
                p.rows_with_warnings,
                result.result_sha256,
                p.to_json(),
                actor.subject,
                now,
            )
            ing.add_validation_run(run)
            ing.transition(batch.id, batch.state, BatchState.VALIDATED, now, latest_run=run_number)
            updated = ing.get_batch(batch.id)
            assert updated is not None  # noqa: S101
        return BatchView(updated, run)

    # ---------------------------------------------------------------- commit
    def commit(
        self,
        actor: Actor,
        batch_id: UUID,
        validation_run: int,
        *,
        accept_partial: bool,
        coverage: CoverageClaim | None,
    ) -> CommitResult:
        require_roles(actor, WRITE_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            ing = tx.ingestion
            batch = self._locked_batch(tx, batch_id, (BatchState.VALIDATED,))
            if validation_run != batch.latest_run:
                raise Conflict(
                    "stale_validation_run",
                    "A newer validation run exists",
                    latest_run=batch.latest_run,
                )
            reviewed = ing.get_validation_run(batch.id, validation_run)
            if reviewed is None or reviewed.outcome != "validated":
                raise Conflict("stale_validation_run", "Validation run is not usable")
            if reviewed.rows_accepted == 0:
                raise Conflict("nothing_to_commit", "No row was accepted")
            if reviewed.rows_rejected and not accept_partial:
                raise Conflict(
                    "partial_not_accepted",
                    "Some rows were rejected; set accept_partial to commit the rest",
                    rows_rejected=reviewed.rows_rejected,
                )
            ing.lock_store(batch.store_id, exclusive=True)
            recorded_at = self._knowledge_time(tx, batch.store_id)
            sink = _Sink(
                write_raw=None,
                write_issues=None,
                write_sales=lambda rows: ing.add_sales(batch, rows, recorded_at),
                write_inventory=lambda rows: ing.add_inventory(batch, rows, recorded_at),
            )
            result = self._evaluate(tx, batch, sink, self._clock.now())
            if result.result_sha256 != reviewed.result_sha256:
                # Raising rolls back every observation inserted above.
                before = reviewed.profile.get("issues_by_code", {})
                after = result.profile.issues_by_code
                new_conflicts = any(
                    after.get(c.value, 0) > int(before.get(c.value, 0)) for c in CONFLICT_CODES
                )
                raise Conflict(
                    "conflicts_with_committed" if new_conflicts else "stale_validation_run",
                    "Data changed since validation; validate again and review",
                )
            record: CoverageRecord | None = None
            uncovered: tuple[date, ...] = ()
            if coverage is not None:
                store = tx.catalog.get_store(batch.store_id)
                assert store is not None  # noqa: S101
                today = self._clock.now().astimezone(ZoneInfo(store.timezone)).date()
                p = result.profile
                check_coverage_claim(
                    coverage,
                    kind=batch.dataset_kind,
                    today=today,
                    rejected_dates=p.rejected_dates,
                    rejected_rows_without_date=p.rejected_without_date,
                    active_coverage=ing.active_coverage(
                        batch.store_id, coverage.start_date, coverage.end_date, batch.id
                    ),
                    other_batches_with_sales=ing.sales_dates_of_other_batches(
                        batch.store_id, coverage.start_date, coverage.end_date, batch.id
                    ),
                )
                record = CoverageRecord(
                    self._new_id(),
                    batch.id,
                    batch.store_id,
                    coverage.start_date,
                    coverage.end_date,
                    recorded_at,
                )
                ing.add_coverage(record)
                uncovered = tuple(
                    d
                    for d in _days(coverage.start_date, coverage.end_date)
                    if d not in p.accepted_dates
                )
            ing.transition(
                batch.id,
                BatchState.VALIDATED,
                BatchState.COMMITTED,
                recorded_at,
                committed_by=actor.subject,
            )
            updated = ing.get_batch(batch.id)
            assert updated is not None  # noqa: S101
        return CommitResult(updated, result.profile.rows_accepted, record, uncovered)

    # ---------------------------------------------------------------- reject, retract
    def reject(self, actor: Actor, batch_id: UUID) -> ImportBatch:
        require_roles(actor, WRITE_ROLES)
        now = self._clock.now()
        with self._uow.transaction(actor.tenant_id) as tx:
            batch = self._locked_batch(tx, batch_id, (BatchState.UPLOADED, BatchState.VALIDATED))
            tx.ingestion.transition(batch.id, batch.state, BatchState.REJECTED, now)
            updated = tx.ingestion.get_batch(batch.id)
        assert updated is not None  # noqa: S101
        return updated

    def retract(self, actor: Actor, batch_id: UUID, reason: str) -> ImportBatch:
        require_roles(actor, WRITE_ROLES)
        clean = reason.strip()
        if not clean:
            raise Invalid("reason_required", "A reason is required to retract a batch")
        if len(clean) > 2_000:
            raise Invalid("reason_too_long", "Reason is limited to 2000 characters")
        with self._uow.transaction(actor.tenant_id) as tx:
            batch = self._locked_batch(tx, batch_id, (BatchState.COMMITTED,))
            tx.ingestion.lock_store(batch.store_id, exclusive=True)
            at = self._knowledge_time(tx, batch.store_id)
            tx.ingestion.add_retraction(batch.id, clean, actor.subject, at)
            tx.ingestion.transition(batch.id, BatchState.COMMITTED, BatchState.RETRACTED, at)
            updated = tx.ingestion.get_batch(batch.id)
        assert updated is not None  # noqa: S101
        return updated

    # ---------------------------------------------------------------- reads
    def get_batch(self, actor: Actor, batch_id: UUID) -> BatchView:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            batch = tx.ingestion.get_batch(batch_id)
            if batch is None:
                raise NotFound("import_batch")
            run = (
                tx.ingestion.get_validation_run(batch.id, batch.latest_run)
                if batch.latest_run
                else None
            )
        return BatchView(batch, run)

    def list_issues(
        self,
        actor: Actor,
        batch_id: UUID,
        *,
        run: int | None,
        severity: Severity | None,
        code: str | None,
        after: int | None,
        limit: int,
    ) -> tuple[int, list[RowIssueRecord]]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            batch = tx.ingestion.get_batch(batch_id)
            if batch is None:
                raise NotFound("import_batch")
            number = run if run is not None else batch.latest_run
            if not 1 <= number <= batch.latest_run:
                raise NotFound("validation_run")
            return number, tx.ingestion.list_issues(
                batch.id,
                number,
                severity=severity,
                code=code,
                after=after,
                limit=page_size(limit),
            )

    def daily_sales(
        self,
        actor: Actor,
        store_id: UUID,
        product_ids: Sequence[UUID],
        start: date,
        end: date,
        as_of: datetime | None,
    ) -> DailySalesResult:
        require_roles(actor, READ_ROLES)
        # as_of is a *logical ingestion time* (see ADR 0004).
        knowledge = resolve_knowledge_time(self._clock.now(), as_of)
        if start > end or (end - start).days + 1 > MAX_QUERY_DAYS:
            raise Invalid("invalid_date_range", f"from <= to, at most {MAX_QUERY_DAYS} days")
        products = list(dict.fromkeys(product_ids))
        if not 1 <= len(products) <= MAX_QUERY_PRODUCTS:
            raise Invalid("invalid_product_list", f"1-{MAX_QUERY_PRODUCTS} products")
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_store(store_id) is None:
                raise NotFound("store")
            if tx.catalog.products_exist(products) != set(products):
                raise NotFound("product")
            # Shared lock, taken before any observation query: waits for an in-flight
            # commit or retraction of this store (or fails with a retryable 409 after
            # lock_timeout). The unit of work is READ COMMITTED, so the statements below
            # get a fresh snapshot after the wait and see that commit. Together with the
            # strict as_of rule this makes the answer for a fixed as_of final (I-D11).
            tx.ingestion.lock_store(store_id, exclusive=False)
            claims = tx.ingestion.coverage_batches_as_of(store_id, start, end, knowledge)
            entries = fold_daily_sales(
                product_ids=products,
                start=start,
                end=end,
                aggregates=tx.ingestion.sales_aggregates(store_id, products, start, end, knowledge),
                coverage=[(s, e) for s, e, _ in claims],
                coverage_batches=claims,
                inventory=tx.ingestion.inventory_evidence(
                    store_id, products, start, end, knowledge
                ),
            )
        return DailySalesResult(knowledge, entries)

    # ---------------------------------------------------------------- lists and history
    def list_batches(
        self,
        actor: Actor,
        *,
        store_id: UUID | None,
        states: Sequence[str] | None,
        cursor: str | None,
        limit: int,
    ) -> BatchPage:
        require_roles(actor, READ_ROLES)
        wanted: list[BatchState] | None = None
        if states:
            try:
                wanted = [BatchState(state) for state in states]
            except ValueError:
                raise Invalid("invalid_state_filter", "Unknown batch state") from None
        before = _parse_cursor(cursor)
        size = page_size(limit)
        with self._uow.transaction(actor.tenant_id) as tx:
            if store_id is not None and tx.catalog.get_store(store_id) is None:
                raise NotFound("store")
            items = tx.ingestion.list_batch_summaries(
                store_id=store_id, states=wanted, before=before, limit=size
            )
        last = items[-1].batch if len(items) == size else None
        return BatchPage(items, _make_cursor(last) if last is not None else None)

    def get_batch_history(self, actor: Actor, batch_id: UUID) -> BatchHistory:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            summary = tx.ingestion.get_batch_summary(batch_id)
            if summary is None:
                raise NotFound("import_batch")
            runs = tx.ingestion.list_validation_runs(batch_id)
        batch = summary.batch
        events = build_events(
            origin=batch.origin,
            state=batch.state.value,
            original_filename=batch.original_filename,
            created_by=batch.created_by,
            created_at=batch.created_at,
            updated_at=batch.updated_at,
            committed_at=batch.committed_at,
            committed_by=batch.committed_by,
            runs=[
                RunFacts(
                    r.run_number,
                    r.outcome,
                    r.rows_total,
                    r.rows_accepted,
                    r.rows_rejected,
                    r.created_by,
                    r.created_at,
                )
                for r in runs
            ],
            retraction=(
                (
                    summary.retraction.recorded_at,
                    summary.retraction.retracted_by,
                    summary.retraction.reason,
                )
                if summary.retraction
                else None
            ),
        )
        return BatchHistory(BatchDetail(summary, runs), events)

    def raw_row(self, actor: Actor, batch_id: UUID, line_number: int) -> RawRowView:
        """The stored cells of one source line, with the file's header names."""
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            batch = tx.ingestion.get_batch(batch_id)
            if batch is None:
                raise NotFound("import_batch")
            cells = tx.ingestion.get_raw_row(batch_id, line_number)
            if cells is None:
                raise NotFound("raw_row")
            profile, _store, source, _snapshot = self._context(tx, batch)
            header = None
            try:
                found = read_header(
                    lambda: tx.objects.open(source.storage_key), profile.spec.file, self.limits
                )
                header = found.names if found is not None else None
            except OSError:
                header = None  # the object store is unavailable: show the cells without names
        return RawRowView(line_number, header, cells)

    def list_profiles(
        self, actor: Actor, *, kind: DatasetKind | None, latest_only: bool
    ) -> list[MappingProfile]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            return tx.ingestion.list_profiles(kind=kind, latest_only=latest_only)

    def unresolved_references(
        self, actor: Actor, store_id: UUID | None
    ) -> list[UnresolvedReference]:
        """Catalog problems found by the latest validation of batches not yet committed."""
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            if store_id is not None and tx.catalog.get_store(store_id) is None:
                raise NotFound("store")
            return tx.ingestion.unresolved_references(store_id, 200)

    def trace(self, actor: Actor, observation_id: UUID) -> TraceRecord:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            record = tx.ingestion.trace(observation_id)
        if record is None:
            raise NotFound("observation")
        return record


def _make_cursor(batch: ImportBatch) -> str:
    """An opaque, URL-safe page token (base64url of ``<created_at>|<id>``)."""
    raw = f"{batch.created_at.isoformat()}|{batch.id}"
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii").rstrip("=")


def _parse_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
        stamp, _, ident = raw.partition("|")
        at = datetime.fromisoformat(stamp)
        if at.utcoffset() is None:
            raise ValueError("naive")
        return at, UUID(ident)
    except ValueError:  # includes binascii.Error and UnicodeDecodeError
        raise Invalid("invalid_cursor", "The page cursor is not valid") from None


def _days(start: date, end: date) -> Iterator[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)
