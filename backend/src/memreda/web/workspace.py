"""HTTP adapter for the workspace read models (``/api/v1``): context, catalog status,
supplier terms per product and the data-quality summary. Read-only."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from memreda.application.catalog import CatalogService
from memreda.application.workspace import DataQualityView, MeView, WorkspaceService
from memreda.catalog.api import CatalogFinding, CatalogSummary, ProductTermsView, TermsValidity
from memreda.core.auth import CurrentActor
from memreda.core.decimal import decimal_str

router = APIRouter(prefix="/api/v1", tags=["workspace"])


class LimitsOut(BaseModel):
    max_file_bytes: int
    max_rows: int
    max_columns: int
    max_cell_chars: int
    max_blank_lines: int


class MeOut(BaseModel):
    subject: str
    kind: str
    roles: list[str]
    auth_method: str
    tenant_id: UUID
    tenant_name: str
    data_origin: str  # "live" | "demonstration"
    server_time: datetime
    ingestion_limits: LimitsOut

    @classmethod
    def of(cls, v: MeView) -> MeOut:
        return cls(
            subject=v.actor.subject,
            kind=v.actor.kind.value,
            roles=sorted(r.value for r in v.actor.roles),
            auth_method=v.actor.auth_method,
            tenant_id=v.tenant.id,
            tenant_name=v.tenant.name,
            data_origin=v.tenant.data_origin.value,
            server_time=v.server_time,
            ingestion_limits=LimitsOut(
                max_file_bytes=v.limits.max_file_bytes,
                max_rows=v.limits.max_rows,
                max_columns=v.limits.max_columns,
                max_cell_chars=v.limits.max_cell_chars,
                max_blank_lines=v.limits.max_blank_lines,
            ),
        )


class CatalogSummaryOut(BaseModel):
    stores: int
    products: int
    suppliers: int
    aliases: int
    unit_conversions: int
    supplier_terms: int
    products_without_alias: int
    products_without_supplier_terms: int

    @classmethod
    def of(cls, s: CatalogSummary) -> CatalogSummaryOut:
        return cls(**{f: getattr(s, f) for f in cls.model_fields})


class CatalogFindingOut(BaseModel):
    code: str
    severity: str
    entity_type: str
    entity_id: UUID
    label: str
    message: str

    @classmethod
    def of(cls, f: CatalogFinding) -> CatalogFindingOut:
        return cls(**{k: getattr(f, k) for k in cls.model_fields})


class ProductTermsOut(BaseModel):
    id: UUID
    supplier_id: UUID
    supplier_code: str
    supplier_name: str
    pack_size_base_qty: str
    moq_packs: int
    unit_cost_minor: int
    currency: str
    lead_time_days_min: int
    lead_time_days_max: int
    valid_from: date
    valid_to: date | None
    validity: str  # current | future | expired, relative to `as_of_date`


class ProductTermsPage(BaseModel):
    as_of_date: date
    terms: list[ProductTermsOut]

    @classmethod
    def of(
        cls, today: date, rows: list[tuple[ProductTermsView, TermsValidity]]
    ) -> ProductTermsPage:
        return cls(
            as_of_date=today,
            terms=[
                ProductTermsOut(
                    id=v.terms.id,
                    supplier_id=v.terms.supplier_id,
                    supplier_code=v.supplier_code,
                    supplier_name=v.supplier_name,
                    pack_size_base_qty=decimal_str(v.terms.pack_size_base_qty),
                    moq_packs=v.terms.moq_packs,
                    unit_cost_minor=v.terms.unit_cost_minor,
                    currency=v.terms.currency,
                    lead_time_days_min=v.terms.lead_time_days_min,
                    lead_time_days_max=v.terms.lead_time_days_max,
                    valid_from=v.terms.valid_from,
                    valid_to=v.terms.valid_to,
                    validity=validity.value,
                )
                for v, validity in rows
            ],
        )


class StoreRefOut(BaseModel):
    id: UUID
    code: str
    name: str
    timezone: str


class ProductQualityOut(BaseModel):
    product_id: UUID
    sku: str
    name: str
    product_days: int
    observed_days: int
    observed_zero_days: int
    missing_days: int
    possibly_censored_days: int
    censored_observed_days: int
    days_without_inventory_evidence: int
    first_observed: date | None
    last_observed: date | None


class TotalsOut(BaseModel):
    product_days: int
    observed_days: int
    observed_zero_days: int
    missing_days: int
    possibly_censored_days: int
    censored_observed_days: int
    days_without_inventory_evidence: int


class CensoredDayOut(BaseModel):
    product_id: UUID
    business_date: date
    status: str
    quantity_base_qty: str | None
    zero_on_hand_snapshots: int


class CoverageOut(BaseModel):
    id: UUID
    batch_id: UUID
    start_date: date
    end_date: date
    recorded_at: datetime


class RollupOut(BaseModel):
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


class LimitationOut(BaseModel):
    code: str
    severity: str
    message: str


class DataQualityOut(BaseModel):
    as_of: datetime
    store: StoreRefOut
    window_from: date | None
    window_to: date | None
    products_truncated: bool
    totals: TotalsOut
    products: list[ProductQualityOut]
    censored_days: list[CensoredDayOut]
    censored_days_total: int
    coverage_records: list[CoverageOut]
    batches: list[RollupOut]
    pending_batches: int
    limitations: list[LimitationOut]

    @classmethod
    def of(cls, v: DataQualityView) -> DataQualityOut:
        t = v.totals
        return cls(
            as_of=v.as_of,
            store=StoreRefOut(
                id=v.store.id, code=v.store.code, name=v.store.name, timezone=v.store.timezone
            ),
            window_from=v.window[0] if v.window else None,
            window_to=v.window[1] if v.window else None,
            products_truncated=v.products_truncated,
            totals=TotalsOut(
                product_days=t.product_days,
                observed_days=t.observed_days,
                observed_zero_days=t.observed_zero_days,
                missing_days=t.missing_days,
                possibly_censored_days=t.possibly_censored_days,
                censored_observed_days=t.censored_observed_days,
                days_without_inventory_evidence=t.days_without_inventory_evidence,
            ),
            products=[
                ProductQualityOut(
                    product_id=r.product.id,
                    sku=r.product.sku,
                    name=r.product.name,
                    product_days=r.quality.product_days,
                    observed_days=r.quality.observed_days,
                    observed_zero_days=r.quality.observed_zero_days,
                    missing_days=r.quality.missing_days,
                    possibly_censored_days=r.quality.possibly_censored_days,
                    censored_observed_days=r.quality.censored_observed_days,
                    days_without_inventory_evidence=r.quality.days_without_inventory_evidence,
                    first_observed=r.quality.first_observed,
                    last_observed=r.quality.last_observed,
                )
                for r in v.products
            ],
            censored_days=[
                CensoredDayOut(
                    product_id=c.product_id,
                    business_date=c.business_date,
                    status=c.status.value,
                    quantity_base_qty=decimal_str(c.quantity_base_qty)
                    if c.quantity_base_qty is not None
                    else None,
                    zero_on_hand_snapshots=c.zero_on_hand_snapshots,
                )
                for c in v.censored_days
            ],
            censored_days_total=v.censored_days_total,
            coverage_records=[
                CoverageOut(
                    id=c.id,
                    batch_id=c.batch_id,
                    start_date=c.start_date,
                    end_date=c.end_date,
                    recorded_at=c.recorded_at,
                )
                for c in v.coverage_records
            ],
            batches=[
                RollupOut(
                    batch_id=r.batch_id,
                    dataset_kind=r.dataset_kind,
                    origin=r.origin,
                    committed_at=r.committed_at,
                    rows_total=r.rows_total,
                    rows_accepted=r.rows_accepted,
                    rows_rejected=r.rows_rejected,
                    rows_with_warnings=r.rows_with_warnings,
                    duplicate_key_groups=r.duplicate_key_groups,
                    issues_by_code=r.issues_by_code,
                )
                for r in v.rollup
            ],
            pending_batches=v.pending_batches,
            limitations=[
                LimitationOut(code=x.code, severity=x.severity, message=x.message)
                for x in v.limitations
            ],
        )


def _workspace(request: Request) -> WorkspaceService:
    service: WorkspaceService = request.app.state.workspace
    return service


def _catalog(request: Request) -> CatalogService:
    service: CatalogService = request.app.state.catalog
    return service


@router.get("/me", response_model=MeOut)
def me(actor: CurrentActor, request: Request) -> MeOut:
    """Who is calling, which tenant, and whether its data is live or demonstration data."""
    return MeOut.of(_workspace(request).me(actor))


@router.get("/catalog/summary", response_model=CatalogSummaryOut)
def catalog_summary(actor: CurrentActor, request: Request) -> CatalogSummaryOut:
    return CatalogSummaryOut.of(_catalog(request).summary(actor))


@router.get("/catalog/findings", response_model=list[CatalogFindingOut])
def catalog_findings(actor: CurrentActor, request: Request) -> list[CatalogFindingOut]:
    """Structural gaps in the catalog. Informational; nothing here blocks an import."""
    return [CatalogFindingOut.of(f) for f in _catalog(request).findings(actor)]


@router.get("/products/{product_id}/supplier-terms", response_model=ProductTermsPage)
def product_supplier_terms(
    product_id: UUID, actor: CurrentActor, request: Request
) -> ProductTermsPage:
    today, rows = _catalog(request).product_terms(actor, product_id)
    return ProductTermsPage.of(today, rows)


@router.get("/data-quality", response_model=DataQualityOut)
def data_quality(
    actor: CurrentActor,
    request: Request,
    store_id: UUID,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    as_of: datetime | None = None,
) -> DataQualityOut:
    view = _workspace(request).data_quality(actor, store_id, from_, to, as_of)
    return DataQualityOut.of(view)
