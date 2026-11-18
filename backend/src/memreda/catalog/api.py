"""Public interface of the catalog module (framework-free).

Catalog entities are insert-only in v1: there are no update or delete paths
(see ADR 0003, "catalog edits" is an open decision). ``CatalogSnapshot`` is an
immutable, in-memory view used by ingestion to resolve products and units.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from memreda.catalog.domain.rules import (
    DEFAULT_CURRENCY,
    DEFAULT_TIMEZONE,
    AliasKind,
    BaseUnit,
    CatalogRuleViolation,
    ConversionError,
    TermsWindow,
    fits_quantity,
    from_base_qty,
    normalize_text,
    normalize_unit,
    parse_factor,
    to_base_qty,
    validate_code,
    validate_name,
    validate_supplier_terms,
    validate_timezone,
)

__all__ = [
    "DEFAULT_CURRENCY",
    "DEFAULT_TIMEZONE",
    "AliasKind",
    "BaseUnit",
    "CatalogFinding",
    "CatalogRepository",
    "CatalogRuleViolation",
    "CatalogSnapshot",
    "CatalogSummary",
    "ConversionError",
    "Product",
    "ProductAlias",
    "ProductResolution",
    "ProductTermsView",
    "SnapshotProduct",
    "Store",
    "Supplier",
    "SupplierProductTerms",
    "TermsValidity",
    "TermsWindow",
    "UnitConversion",
    "fits_quantity",
    "from_base_qty",
    "normalize_text",
    "normalize_unit",
    "parse_factor",
    "terms_validity",
    "to_base_qty",
    "validate_code",
    "validate_name",
    "validate_supplier_terms",
    "validate_timezone",
]


@dataclass(frozen=True, slots=True)
class Store:
    id: UUID
    tenant_id: UUID
    code: str
    name: str
    timezone: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Product:
    id: UUID
    tenant_id: UUID
    sku: str
    name: str
    base_unit: BaseUnit
    created_at: datetime


@dataclass(frozen=True, slots=True)
class UnitConversion:
    product_id: UUID
    unit: str  # normalized
    unit_label: str  # as entered
    factor: Decimal  # 1 unit = factor * base unit
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ProductAlias:
    id: UUID
    product_id: UUID
    source_system: str  # normalized
    kind: AliasKind
    value_normalized: str
    value_original: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Supplier:
    id: UUID
    tenant_id: UUID
    code: str
    name: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SupplierProductTerms:
    id: UUID
    supplier_id: UUID
    product_id: UUID
    pack_size_base_qty: Decimal
    moq_packs: int
    unit_cost_minor: int  # per pack, kobo
    currency: str
    lead_time_days_min: int
    lead_time_days_max: int
    valid_from: date
    valid_to: date | None
    created_at: datetime


class TermsValidity(StrEnum):
    CURRENT = "current"
    FUTURE = "future"
    EXPIRED = "expired"


def terms_validity(window: TermsWindow, today: date) -> TermsValidity:
    """Whether supplier terms apply on ``today`` (a business date)."""
    if today < window.valid_from:
        return TermsValidity.FUTURE
    if window.valid_to is not None and today > window.valid_to:
        return TermsValidity.EXPIRED
    return TermsValidity.CURRENT


@dataclass(frozen=True, slots=True)
class ProductTermsView:
    """Supplier terms for one product, with the supplier's identity."""

    terms: SupplierProductTerms
    supplier_code: str
    supplier_name: str


@dataclass(frozen=True, slots=True)
class CatalogSummary:
    stores: int
    products: int
    suppliers: int
    aliases: int
    unit_conversions: int
    supplier_terms: int
    products_without_alias: int
    products_without_supplier_terms: int


@dataclass(frozen=True, slots=True)
class CatalogFinding:
    """A structural gap in the catalog (not an import error). Informational: nothing here
    blocks an import."""

    code: str
    severity: str  # "info" | "warning"
    entity_type: str  # "product" | "supplier"
    entity_id: UUID
    label: str  # SKU or supplier code
    message: str


@dataclass(frozen=True, slots=True)
class ProductResolution:
    product_id: UUID | None
    ambiguous: bool = False


@dataclass(frozen=True, slots=True)
class SnapshotProduct:
    id: UUID
    sku: str
    base_unit: BaseUnit
    conversions: Mapping[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    """All products, aliases and conversions of one tenant at one moment."""

    products: Mapping[UUID, SnapshotProduct]
    sku_index: Mapping[str, UUID]
    aliases: Mapping[tuple[str, AliasKind, str], UUID]

    def resolve(self, source_system: str, kind: AliasKind, value: str) -> ProductResolution:
        """Alias first; for codes also an exact SKU match. Disagreement is ambiguous.

        There is no fuzzy matching: unknown values stay unknown.
        """
        alias = self.aliases.get((normalize_text(source_system), kind, normalize_text(value)))
        sku = self.sku_index.get(value.strip()) if kind is AliasKind.CODE else None
        if alias is not None and sku is not None and alias != sku:
            return ProductResolution(None, ambiguous=True)
        return ProductResolution(alias or sku)


class CatalogRepository(Protocol):
    """Bound to one tenant and one open transaction."""

    def add_store(self, store: Store) -> None: ...
    def get_store(self, store_id: UUID) -> Store | None: ...
    def find_store_by_code(self, code: str) -> Store | None: ...
    def list_stores(self, after: str | None, limit: int) -> list[Store]: ...

    def add_product(self, product: Product) -> None: ...
    def get_product(self, product_id: UUID) -> Product | None: ...
    def find_product_by_sku(self, sku: str) -> Product | None: ...
    def list_products(
        self, after: str | None, limit: int, query: str | None = None
    ) -> list[Product]: ...
    def products_exist(self, product_ids: list[UUID]) -> set[UUID]: ...

    def add_conversion(self, conversion: UnitConversion) -> None: ...
    def get_conversion(self, product_id: UUID, unit: str) -> UnitConversion | None: ...
    def list_conversions(self, product_id: UUID) -> list[UnitConversion]: ...

    def add_alias(self, alias: ProductAlias) -> None: ...
    def find_alias(
        self, source_system: str, kind: AliasKind, value: str
    ) -> ProductAlias | None: ...
    def list_aliases(self, product_id: UUID) -> list[ProductAlias]: ...

    def add_supplier(self, supplier: Supplier) -> None: ...
    def get_supplier(self, supplier_id: UUID) -> Supplier | None: ...
    def find_supplier_by_code(self, code: str) -> Supplier | None: ...
    def list_suppliers(self, after: str | None, limit: int) -> list[Supplier]: ...

    def add_terms(self, terms: SupplierProductTerms) -> None: ...
    def list_terms(self, supplier_id: UUID) -> list[SupplierProductTerms]: ...
    def lock_supplier_product(self, supplier_id: UUID, product_id: UUID) -> None:
        """Serialize concurrent terms changes for one supplier-product pair."""
        ...

    def list_terms_for_product(self, product_id: UUID) -> list[ProductTermsView]: ...
    def summary(self) -> CatalogSummary: ...
    def findings(self, today: date, limit: int) -> list[CatalogFinding]: ...

    def snapshot(self) -> CatalogSnapshot: ...
