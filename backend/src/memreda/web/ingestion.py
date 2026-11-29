"""HTTP adapter for ingestion use cases (``/api/v1``).

Upload is a raw request body (``Content-Type: text/csv``), streamed to a
staging file and hashed while it arrives, so the size limit is enforced
before anything is stored. The client's file name is metadata only.
"""

from __future__ import annotations

import hashlib
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from memreda.application.common import READ_ROLES, WRITE_ROLES, require_roles
from memreda.application.ingestion import (
    ALLOWED_MEDIA_TYPES,
    BatchHistory,
    BatchView,
    IngestionService,
    StagedUpload,
)
from memreda.core.auth import CurrentActor
from memreda.core.decimal import decimal_str
from memreda.core.errors import DomainError
from memreda.ingestion.api import (
    ISSUE_INFO,
    BatchSummary,
    CoverageClaim,
    DatasetKind,
    ImportBatch,
    MappingProfile,
    RunSummary,
    Severity,
    ValidationRun,
    issue_level,
    severity_of,
)

router = APIRouter(prefix="/api/v1", tags=["ingestion"])


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProfileIn(_In):
    name: str = Field(max_length=100)
    spec: dict[str, Any]


class ProfileOut(BaseModel):
    id: UUID
    name: str
    version: int
    dataset_kind: str
    spec_sha256: str
    spec: dict[str, Any]
    created_at: datetime

    @classmethod
    def of(cls, p: MappingProfile) -> ProfileOut:
        return cls(
            id=p.id,
            name=p.name,
            version=p.version,
            dataset_kind=p.spec.dataset_kind,
            spec_sha256=p.spec_sha256,
            spec=p.spec.model_dump(mode="json"),
            created_at=p.created_at,
        )


class RunOut(BaseModel):
    run_number: int
    outcome: str
    rows_total: int
    rows_accepted: int
    rows_rejected: int
    rows_with_warnings: int
    result_sha256: str | None
    quality_profile: dict[str, Any] | None
    created_by: str | None = None
    created_at: datetime

    @classmethod
    def of(cls, run: ValidationRun | RunSummary) -> RunOut:
        return cls(
            run_number=run.run_number,
            outcome=run.outcome,
            rows_total=run.rows_total,
            rows_accepted=run.rows_accepted,
            rows_rejected=run.rows_rejected,
            rows_with_warnings=run.rows_with_warnings,
            result_sha256=run.result_sha256,
            quality_profile=run.profile if isinstance(run, ValidationRun) else None,
            created_by=run.created_by,
            created_at=run.created_at,
        )


class BatchOut(BaseModel):
    id: UUID
    store_id: UUID
    profile_id: UUID
    source_file_id: UUID
    dataset_kind: str
    original_filename: str | None
    origin: str
    state: str
    latest_run: int
    failure_code: str | None
    created_by: str
    created_at: datetime
    committed_at: datetime | None
    committed_by: str | None
    latest_validation: RunOut | None = None

    @classmethod
    def of(cls, b: ImportBatch, view: BatchView | None = None) -> BatchOut:
        return cls(**cls._fields(b), latest_validation=_run_of(view.run) if view else None)

    @staticmethod
    def _fields(b: ImportBatch) -> dict[str, Any]:
        return {
            "id": b.id,
            "store_id": b.store_id,
            "profile_id": b.profile_id,
            "source_file_id": b.source_file_id,
            "dataset_kind": b.dataset_kind.value,
            "original_filename": b.original_filename,
            "origin": b.origin,
            "state": b.state.value,
            "latest_run": b.latest_run,
            "failure_code": b.failure_code,
            "created_by": b.created_by,
            "created_at": b.created_at,
            "committed_at": b.committed_at,
            "committed_by": b.committed_by,
        }


def _run_of(run: ValidationRun | RunSummary | None) -> RunOut | None:
    return RunOut.of(run) if run is not None else None


class SourceFileOut(BaseModel):
    content_sha256: str
    byte_size: int


class ProfileRefOut(BaseModel):
    id: UUID
    name: str
    version: int
    spec_sha256: str


class RetractionOut(BaseModel):
    reason: str
    retracted_by: str
    recorded_at: datetime


class BatchSummaryOut(BatchOut):
    source_file: SourceFileOut
    profile: ProfileRefOut
    retraction: RetractionOut | None = None

    @classmethod
    def of_summary(cls, x: BatchSummary) -> BatchSummaryOut:
        return cls(
            **BatchOut._fields(x.batch),
            latest_validation=_run_of(x.latest_run),
            source_file=SourceFileOut(content_sha256=x.source_sha256, byte_size=x.source_byte_size),
            profile=ProfileRefOut(
                id=x.batch.profile_id,
                name=x.profile_name,
                version=x.profile_version,
                spec_sha256=x.profile_spec_sha256,
            ),
            retraction=RetractionOut(
                reason=x.retraction.reason,
                retracted_by=x.retraction.retracted_by,
                recorded_at=x.retraction.recorded_at,
            )
            if x.retraction
            else None,
        )


class EventOut(BaseModel):
    type: str
    at: datetime
    by: str | None
    detail: dict[str, Any]


class BatchDetailOut(BatchSummaryOut):
    runs: list[RunOut]
    events: list[EventOut]

    @classmethod
    def of_history(cls, h: BatchHistory) -> BatchDetailOut:
        base = BatchSummaryOut.of_summary(h.detail.summary)
        data = base.model_dump()
        latest = next(
            (r for r in h.detail.runs if r.run_number == h.detail.summary.batch.latest_run), None
        )
        # The detail carries the latest run WITH its quality profile (the list view does not).
        data["latest_validation"] = RunOut.of(latest).model_dump() if latest else None
        return cls(
            **data,
            runs=[RunOut.of(r) for r in h.detail.runs],
            events=[EventOut(type=e.type, at=e.at, by=e.by, detail=e.detail) for e in h.events],
        )


class BatchListPage(BaseModel):
    items: list[BatchSummaryOut]
    next_cursor: str | None


class RawRowOut(BaseModel):
    line_number: int
    header: list[str] | None
    cells: list[str]


class ProfileListItem(BaseModel):
    id: UUID
    name: str
    version: int
    dataset_kind: str
    spec_sha256: str
    created_by: str
    created_at: datetime


class IssueCodeOut(BaseModel):
    code: str
    severity: str
    level: str  # "file" (the batch fails) or "row"
    title: str
    meaning: str
    remedy: str


class UnresolvedReferenceOut(BaseModel):
    code: str
    column: str | None
    raw_value: str | None
    occurrences: int
    first_line: int | None
    batch_ids: list[UUID]


class IssueOut(BaseModel):
    ordinal: int
    line_number: int | None
    column: str | None
    code: str
    severity: str
    raw_value: str | None
    message: str
    details: dict[str, Any]


class IssuePage(BaseModel):
    run_number: int
    issues: list[IssueOut]
    next_after: int | None


class CoverageIn(_In):
    start_date: date
    end_date: date


class CommitIn(_In):
    validation_run: int = Field(ge=1)
    accept_partial: bool = False
    coverage: CoverageIn | None = None


class CommitOut(BaseModel):
    batch: BatchOut
    observations_created: int
    coverage_record_id: UUID | None
    coverage_dates_without_rows: list[date]


class RetractIn(_In):
    reason: str = Field(max_length=2_000)


class DailySalesOut(BaseModel):
    product_id: UUID
    business_date: date
    status: str
    quantity_base_qty: str | None
    value_kind: str | None
    observation_count: int
    batch_ids: list[UUID]
    inventory_snapshots: int
    zero_on_hand_snapshots: int
    censoring: str
    coverage_batch_id: UUID | None = None


class DailySalesPage(BaseModel):
    as_of: datetime
    store_id: UUID
    entries: list[DailySalesOut]


def _svc(request: Request) -> IngestionService:
    service: IngestionService = request.app.state.ingestion
    return service


@router.post("/mapping-profiles", status_code=201, response_model=ProfileOut)
def create_profile(body: ProfileIn, actor: CurrentActor, request: Request) -> ProfileOut:
    return ProfileOut.of(_svc(request).create_profile(actor, body.name, body.spec))


@router.get("/mapping-profiles", response_model=list[ProfileListItem])
def list_profiles(
    actor: CurrentActor,
    request: Request,
    kind: DatasetKind | None = None,
    latest_only: bool = True,
) -> list[ProfileListItem]:
    profiles = _svc(request).list_profiles(actor, kind=kind, latest_only=latest_only)
    return [
        ProfileListItem(
            id=p.id,
            name=p.name,
            version=p.version,
            dataset_kind=p.spec.dataset_kind,
            spec_sha256=p.spec_sha256,
            created_by=p.created_by,
            created_at=p.created_at,
        )
        for p in profiles
    ]


@router.get("/mapping-profiles/{profile_id}", response_model=ProfileOut)
def get_profile(profile_id: UUID, actor: CurrentActor, request: Request) -> ProfileOut:
    return ProfileOut.of(_svc(request).get_profile(actor, profile_id))


@router.post("/import-batches", status_code=201, response_model=BatchOut)
async def upload(
    request: Request,
    actor: CurrentActor,
    store_id: Annotated[UUID, Query()],
    profile_id: Annotated[UUID, Query()],
    original_filename: Annotated[str | None, Header(alias="X-Original-Filename")] = None,
) -> BatchOut:
    require_roles(actor, WRITE_ROLES)
    service = _svc(request)
    limit = service.limits.max_file_bytes
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type not in ALLOWED_MEDIA_TYPES:
        raise DomainError(
            "unsupported_media_type",
            415,
            "Unsupported media type",
            allowed=sorted(ALLOWED_MEDIA_TYPES),
        )
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise DomainError("file_too_large", 413, "File too large", limit_bytes=limit)
    staging_dir: Path = request.app.state.prepare_upload_staging()
    with tempfile.NamedTemporaryFile(dir=staging_dir) as staging:
        digest, size = hashlib.sha256(), 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise DomainError("file_too_large", 413, "File too large", limit_bytes=limit)
            digest.update(chunk)
            staging.write(chunk)
        staging.flush()
        staged = StagedUpload(
            Path(staging.name),
            digest.hexdigest(),
            size,
            media_type,
            unquote(original_filename) if original_filename else None,
        )
        batch = await run_in_threadpool(service.upload, actor, store_id, profile_id, staged)
    return BatchOut.of(batch)


@router.get("/import-batches", response_model=BatchListPage)
def list_batches(
    actor: CurrentActor,
    request: Request,
    store_id: UUID | None = None,
    state: Annotated[list[str] | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> BatchListPage:
    page = _svc(request).list_batches(
        actor, store_id=store_id, states=state, cursor=cursor, limit=limit
    )
    return BatchListPage(
        items=[BatchSummaryOut.of_summary(x) for x in page.items], next_cursor=page.next_cursor
    )


@router.get("/import-batches/{batch_id}", response_model=BatchDetailOut)
def get_batch(batch_id: UUID, actor: CurrentActor, request: Request) -> BatchDetailOut:
    return BatchDetailOut.of_history(_svc(request).get_batch_history(actor, batch_id))


@router.get("/import-batches/{batch_id}/raw-rows/{line_number}", response_model=RawRowOut)
def get_raw_row(
    batch_id: UUID,
    line_number: Annotated[int, PathParam(ge=1)],
    actor: CurrentActor,
    request: Request,
) -> RawRowOut:
    row = _svc(request).raw_row(actor, batch_id, line_number)
    return RawRowOut(
        line_number=row.line_number,
        header=list(row.header) if row.header is not None else None,
        cells=list(row.cells),
    )


@router.post("/import-batches/{batch_id}/validate", response_model=BatchOut)
def validate(batch_id: UUID, actor: CurrentActor, request: Request) -> BatchOut:
    view = _svc(request).validate(actor, batch_id)
    return BatchOut.of(view.batch, view)


@router.get("/import-batches/{batch_id}/issues", response_model=IssuePage)
def list_issues(
    batch_id: UUID,
    actor: CurrentActor,
    request: Request,
    run: Annotated[int | None, Query(ge=1)] = None,
    severity: Severity | None = None,
    code: Annotated[str | None, Query(max_length=64)] = None,
    after: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> IssuePage:
    number, records = _svc(request).list_issues(
        actor, batch_id, run=run, severity=severity, code=code, after=after, limit=limit
    )
    issues = [
        IssueOut(
            ordinal=r.ordinal,
            line_number=r.issue.line_number,
            column=r.issue.column,
            code=r.issue.code.value,
            severity=r.issue.severity.value,
            raw_value=r.issue.raw_value,
            message=r.issue.message,
            details=r.issue.details,
        )
        for r in records
    ]
    next_after = issues[-1].ordinal if len(issues) == limit else None
    return IssuePage(run_number=number, issues=issues, next_after=next_after)


@router.post("/import-batches/{batch_id}/commit", response_model=CommitOut)
def commit(batch_id: UUID, body: CommitIn, actor: CurrentActor, request: Request) -> CommitOut:
    claim = (
        CoverageClaim(body.coverage.start_date, body.coverage.end_date) if body.coverage else None
    )
    result = _svc(request).commit(
        actor, batch_id, body.validation_run, accept_partial=body.accept_partial, coverage=claim
    )
    return CommitOut(
        batch=BatchOut.of(result.batch),
        observations_created=result.observations_created,
        coverage_record_id=result.coverage.id if result.coverage else None,
        coverage_dates_without_rows=list(result.coverage_dates_without_rows),
    )


@router.post("/import-batches/{batch_id}/reject", response_model=BatchOut)
def reject(batch_id: UUID, actor: CurrentActor, request: Request) -> BatchOut:
    return BatchOut.of(_svc(request).reject(actor, batch_id))


@router.post("/import-batches/{batch_id}/retract", response_model=BatchOut)
def retract(batch_id: UUID, body: RetractIn, actor: CurrentActor, request: Request) -> BatchOut:
    return BatchOut.of(_svc(request).retract(actor, batch_id, body.reason))


@router.get("/daily-sales", response_model=DailySalesPage)
def daily_sales(
    actor: CurrentActor,
    request: Request,
    store_id: UUID,
    product_id: Annotated[list[UUID], Query(min_length=1, max_length=100)],
    from_: Annotated[date, Query(alias="from")],
    to: date,
    as_of: datetime | None = None,
) -> DailySalesPage:
    result = _svc(request).daily_sales(actor, store_id, product_id, from_, to, as_of)
    return DailySalesPage(
        as_of=result.as_of,
        store_id=store_id,
        entries=[
            DailySalesOut(
                product_id=e.product_id,
                business_date=e.business_date,
                status=e.status.value,
                quantity_base_qty=decimal_str(e.quantity_base_qty)
                if e.quantity_base_qty is not None
                else None,
                value_kind=e.value_kind,
                observation_count=e.observation_count,
                batch_ids=list(e.batch_ids),
                inventory_snapshots=e.inventory_snapshots,
                zero_on_hand_snapshots=e.zero_on_hand_snapshots,
                censoring=e.censoring.value,
                coverage_batch_id=e.coverage_batch_id,
            )
            for e in result.entries
        ],
    )


@router.get("/issue-codes", response_model=list[IssueCodeOut])
def issue_codes(actor: CurrentActor) -> list[IssueCodeOut]:
    """What every validation code means. The single source of truth for the UI."""
    require_roles(actor, READ_ROLES)
    return [
        IssueCodeOut(
            code=code.value,
            severity=severity_of(code).value,
            level=issue_level(code),
            title=info.title,
            meaning=info.meaning,
            remedy=info.remedy,
        )
        for code, info in ISSUE_INFO.items()
    ]


@router.get("/ingestion/unresolved-references", response_model=list[UnresolvedReferenceOut])
def unresolved_references(
    actor: CurrentActor, request: Request, store_id: UUID | None = None
) -> list[UnresolvedReferenceOut]:
    """Values in uncommitted batches that the catalog could not resolve."""
    return [
        UnresolvedReferenceOut(
            code=r.code,
            column=r.column,
            raw_value=r.raw_value,
            occurrences=r.occurrences,
            first_line=r.first_line,
            batch_ids=list(r.batch_ids),
        )
        for r in _svc(request).unresolved_references(actor, store_id)
    ]


@router.get("/observations/{observation_id}/trace")
def trace(observation_id: UUID, actor: CurrentActor, request: Request) -> dict[str, Any]:
    t = _svc(request).trace(actor, observation_id)
    return {
        "observation_id": str(t.observation_id),
        "observation_kind": t.observation_kind,
        "observation": t.observation,
        "raw_row": {"id": str(t.raw_row_id), "line_number": t.line_number, "cells": list(t.cells)},
        "batch": {"id": str(t.batch_id), "state": t.batch_state.value},
        "profile": {
            "id": str(t.profile_id),
            "name": t.profile_name,
            "version": t.profile_version,
            "spec_sha256": t.profile_sha256,
        },
        "source_file_sha256": t.source_file_sha256,
    }
