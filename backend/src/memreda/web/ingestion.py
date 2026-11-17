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
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from memreda.application.common import WRITE_ROLES, require_roles
from memreda.application.ingestion import (
    ALLOWED_MEDIA_TYPES,
    BatchView,
    IngestionService,
    StagedUpload,
)
from memreda.core.auth import CurrentActor
from memreda.core.decimal import decimal_str
from memreda.core.errors import DomainError
from memreda.ingestion.api import CoverageClaim, ImportBatch, MappingProfile, Severity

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
    quality_profile: dict[str, Any]
    created_at: datetime


class BatchOut(BaseModel):
    id: UUID
    store_id: UUID
    profile_id: UUID
    source_file_id: UUID
    dataset_kind: str
    original_filename: str | None
    state: str
    latest_run: int
    failure_code: str | None
    created_at: datetime
    committed_at: datetime | None
    latest_validation: RunOut | None = None

    @classmethod
    def of(cls, b: ImportBatch, view: BatchView | None = None) -> BatchOut:
        run = view.run if view else None
        return cls(
            id=b.id,
            store_id=b.store_id,
            profile_id=b.profile_id,
            source_file_id=b.source_file_id,
            dataset_kind=b.dataset_kind.value,
            original_filename=b.original_filename,
            state=b.state.value,
            latest_run=b.latest_run,
            failure_code=b.failure_code,
            created_at=b.created_at,
            committed_at=b.committed_at,
            latest_validation=RunOut(
                run_number=run.run_number,
                outcome=run.outcome,
                rows_total=run.rows_total,
                rows_accepted=run.rows_accepted,
                rows_rejected=run.rows_rejected,
                rows_with_warnings=run.rows_with_warnings,
                result_sha256=run.result_sha256,
                quality_profile=run.profile,
                created_at=run.created_at,
            )
            if run
            else None,
        )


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
    staging_dir: Path = request.app.state.upload_staging_dir
    staging_dir.mkdir(parents=True, exist_ok=True)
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
            Path(staging.name), digest.hexdigest(), size, media_type, original_filename
        )
        batch = await run_in_threadpool(service.upload, actor, store_id, profile_id, staged)
    return BatchOut.of(batch)


@router.get("/import-batches/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: UUID, actor: CurrentActor, request: Request) -> BatchOut:
    view = _svc(request).get_batch(actor, batch_id)
    return BatchOut.of(view.batch, view)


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
            )
            for e in result.entries
        ],
    )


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
