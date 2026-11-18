"""HTTP adapter for catalog use cases (``/api/v1``)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from memreda.application.catalog import CatalogService, NewProduct, NewStore, NewTerms
from memreda.catalog.api import (
    DEFAULT_TIMEZONE,
    Product,
    ProductAlias,
    Store,
    Supplier,
    SupplierProductTerms,
    UnitConversion,
)
from memreda.core.auth import CurrentActor
from memreda.core.decimal import decimal_str

router = APIRouter(prefix="/api/v1", tags=["catalog"])
Limit = Annotated[int, Query(ge=1, le=500)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StoreIn(_In):
    code: str = Field(max_length=64)
    name: str = Field(max_length=200)
    timezone: str = Field(default=DEFAULT_TIMEZONE, max_length=64)


class StoreOut(BaseModel):
    id: UUID
    code: str
    name: str
    timezone: str
    created_at: datetime

    @classmethod
    def of(cls, s: Store) -> StoreOut:
        return cls(id=s.id, code=s.code, name=s.name, timezone=s.timezone, created_at=s.created_at)


class ProductIn(_In):
    sku: str = Field(max_length=64)
    name: str = Field(max_length=200)
    base_unit: str = Field(max_length=16)


class ProductOut(BaseModel):
    id: UUID
    sku: str
    name: str
    base_unit: str
    created_at: datetime

    @classmethod
    def of(cls, p: Product) -> ProductOut:
        return cls(
            id=p.id, sku=p.sku, name=p.name, base_unit=p.base_unit.value, created_at=p.created_at
        )


class ConversionIn(_In):
    unit: str = Field(max_length=32)
    factor: str = Field(max_length=40, description='Exact decimal as a string, e.g. "24"')


class ConversionOut(BaseModel):
    product_id: UUID
    unit: str
    unit_label: str
    factor: str
    created_at: datetime

    @classmethod
    def of(cls, c: UnitConversion) -> ConversionOut:
        return cls(
            product_id=c.product_id,
            unit=c.unit,
            unit_label=c.unit_label,
            factor=decimal_str(c.factor),
            created_at=c.created_at,
        )


class AliasIn(_In):
    source_system: str = Field(max_length=64)
    kind: Literal["code", "name"]
    value: str = Field(max_length=200)


class AliasOut(BaseModel):
    id: UUID
    product_id: UUID
    source_system: str
    kind: str
    value_normalized: str
    value_original: str
    created_at: datetime

    @classmethod
    def of(cls, a: ProductAlias) -> AliasOut:
        return cls(
            id=a.id,
            product_id=a.product_id,
            source_system=a.source_system,
            kind=a.kind.value,
            value_normalized=a.value_normalized,
            value_original=a.value_original,
            created_at=a.created_at,
        )


class SupplierIn(_In):
    code: str = Field(max_length=64)
    name: str = Field(max_length=200)


class SupplierOut(BaseModel):
    id: UUID
    code: str
    name: str
    created_at: datetime

    @classmethod
    def of(cls, s: Supplier) -> SupplierOut:
        return cls(id=s.id, code=s.code, name=s.name, created_at=s.created_at)


class TermsIn(_In):
    product_id: UUID
    pack_size_base_qty: str = Field(max_length=40)
    moq_packs: int = Field(ge=1, le=1_000_000)
    unit_cost_minor: int = Field(ge=0, le=2**63 - 1)
    currency: Literal["NGN"] = "NGN"
    lead_time_days_min: int = Field(ge=0, le=365)
    lead_time_days_max: int = Field(ge=0, le=365)
    valid_from: date
    valid_to: date | None = None


class TermsOut(BaseModel):
    id: UUID
    supplier_id: UUID
    product_id: UUID
    pack_size_base_qty: str
    moq_packs: int
    unit_cost_minor: int
    currency: str
    lead_time_days_min: int
    lead_time_days_max: int
    valid_from: date
    valid_to: date | None
    created_at: datetime

    @classmethod
    def of(cls, t: SupplierProductTerms) -> TermsOut:
        return cls(
            id=t.id,
            supplier_id=t.supplier_id,
            product_id=t.product_id,
            pack_size_base_qty=decimal_str(t.pack_size_base_qty),
            moq_packs=t.moq_packs,
            unit_cost_minor=t.unit_cost_minor,
            currency=t.currency,
            lead_time_days_min=t.lead_time_days_min,
            lead_time_days_max=t.lead_time_days_max,
            valid_from=t.valid_from,
            valid_to=t.valid_to,
            created_at=t.created_at,
        )


def _svc(request: Request) -> CatalogService:
    service: CatalogService = request.app.state.catalog
    return service


@router.post("/stores", status_code=201, response_model=StoreOut)
def create_store(body: StoreIn, actor: CurrentActor, request: Request) -> StoreOut:
    return StoreOut.of(
        _svc(request).create_store(actor, NewStore(body.code, body.name, body.timezone))
    )


@router.get("/stores", response_model=list[StoreOut])
def list_stores(
    actor: CurrentActor, request: Request, after: str | None = None, limit: Limit = 100
) -> list[StoreOut]:
    return [StoreOut.of(s) for s in _svc(request).list_stores(actor, after, limit)]


@router.get("/stores/{store_id}", response_model=StoreOut)
def get_store(store_id: UUID, actor: CurrentActor, request: Request) -> StoreOut:
    return StoreOut.of(_svc(request).get_store(actor, store_id))


@router.post("/products", status_code=201, response_model=ProductOut)
def create_product(body: ProductIn, actor: CurrentActor, request: Request) -> ProductOut:
    return ProductOut.of(
        _svc(request).create_product(actor, NewProduct(body.sku, body.name, body.base_unit))
    )


@router.get("/products", response_model=list[ProductOut])
def list_products(
    actor: CurrentActor,
    request: Request,
    after: str | None = None,
    limit: Limit = 100,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> list[ProductOut]:
    """Products by SKU order. ``q`` matches SKU, name or alias text (case-insensitive)."""
    return [ProductOut.of(p) for p in _svc(request).list_products(actor, after, limit, q)]


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: UUID, actor: CurrentActor, request: Request) -> ProductOut:
    return ProductOut.of(_svc(request).get_product(actor, product_id))


@router.post(
    "/products/{product_id}/unit-conversions", status_code=201, response_model=ConversionOut
)
def add_conversion(
    product_id: UUID, body: ConversionIn, actor: CurrentActor, request: Request
) -> ConversionOut:
    return ConversionOut.of(
        _svc(request).add_unit_conversion(actor, product_id, body.unit, body.factor)
    )


@router.get("/products/{product_id}/unit-conversions", response_model=list[ConversionOut])
def list_conversions(
    product_id: UUID, actor: CurrentActor, request: Request
) -> list[ConversionOut]:
    return [ConversionOut.of(c) for c in _svc(request).list_unit_conversions(actor, product_id)]


@router.post("/products/{product_id}/aliases", status_code=201, response_model=AliasOut)
def add_alias(
    product_id: UUID, body: AliasIn, actor: CurrentActor, request: Request, response: Response
) -> AliasOut:
    alias, created = _svc(request).add_alias(
        actor, product_id, body.source_system, body.kind, body.value
    )
    if not created:
        response.status_code = 200
    return AliasOut.of(alias)


@router.get("/products/{product_id}/aliases", response_model=list[AliasOut])
def list_aliases(product_id: UUID, actor: CurrentActor, request: Request) -> list[AliasOut]:
    return [AliasOut.of(a) for a in _svc(request).list_aliases(actor, product_id)]


@router.post("/suppliers", status_code=201, response_model=SupplierOut)
def create_supplier(body: SupplierIn, actor: CurrentActor, request: Request) -> SupplierOut:
    return SupplierOut.of(_svc(request).create_supplier(actor, body.code, body.name))


@router.get("/suppliers", response_model=list[SupplierOut])
def list_suppliers(
    actor: CurrentActor, request: Request, after: str | None = None, limit: Limit = 100
) -> list[SupplierOut]:
    return [SupplierOut.of(s) for s in _svc(request).list_suppliers(actor, after, limit)]


@router.post("/suppliers/{supplier_id}/product-terms", status_code=201, response_model=TermsOut)
def add_terms(supplier_id: UUID, body: TermsIn, actor: CurrentActor, request: Request) -> TermsOut:
    cmd = NewTerms(
        product_id=body.product_id,
        pack_size_base_qty=body.pack_size_base_qty,
        moq_packs=body.moq_packs,
        unit_cost_minor=body.unit_cost_minor,
        lead_time_days_min=body.lead_time_days_min,
        lead_time_days_max=body.lead_time_days_max,
        valid_from=body.valid_from,
        valid_to=body.valid_to,
        currency=body.currency,
    )
    return TermsOut.of(_svc(request).add_supplier_terms(actor, supplier_id, cmd))


@router.get("/suppliers/{supplier_id}/product-terms", response_model=list[TermsOut])
def list_terms(supplier_id: UUID, actor: CurrentActor, request: Request) -> list[TermsOut]:
    return [TermsOut.of(t) for t in _svc(request).list_supplier_terms(actor, supplier_id)]
