"""SQL adapter for ``CatalogRepository`` (SQLAlchemy Core).

Queries filter on ``tenant_id`` explicitly; PostgreSQL RLS enforces the same.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable
from datetime import date
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    Column,
    Connection,
    Date,
    DateTime,
    Integer,
    Numeric,
    Row,
    Table,
    Text,
    Uuid,
    and_,
    exists,
    func,
    insert,
    or_,
    select,
    text,
)

from memreda.catalog.api import (
    AliasKind,
    BaseUnit,
    CatalogFinding,
    CatalogSnapshot,
    CatalogSummary,
    Product,
    ProductAlias,
    ProductTermsView,
    SnapshotProduct,
    Store,
    Supplier,
    SupplierProductTerms,
    UnitConversion,
)
from memreda.catalog.domain.rules import normalize_text
from memreda.core.db import module_metadata

metadata = module_metadata("catalog")

store = Table(
    "store",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("code", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("timezone", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
product = Table(
    "product",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("sku", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("base_unit", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
unit_conversion = Table(
    "unit_conversion",
    metadata,
    Column("tenant_id", Uuid, primary_key=True),
    Column("product_id", Uuid, primary_key=True),
    Column("unit", Text, primary_key=True),
    Column("unit_label", Text, nullable=False),
    Column("factor", Numeric(24, 6), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
product_alias = Table(
    "product_alias",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("product_id", Uuid, nullable=False),
    Column("source_system", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("value_normalized", Text, nullable=False),
    Column("value_original", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
supplier = Table(
    "supplier",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("code", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
supplier_product_terms = Table(
    "supplier_product_terms",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("supplier_id", Uuid, nullable=False),
    Column("product_id", Uuid, nullable=False),
    Column("pack_size_base_qty", Numeric(24, 6), nullable=False),
    Column("moq_packs", Integer, nullable=False),
    Column("unit_cost_minor", BigInteger, nullable=False),
    Column("currency", CHAR(3), nullable=False),
    Column("lead_time_days_min", Integer, nullable=False),
    Column("lead_time_days_max", Integer, nullable=False),
    Column("valid_from", Date, nullable=False),
    Column("valid_to", Date),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

_CATALOG_LOCK_CLASS = 0x43415441  # "CATA"
_LIKE_ESCAPE = "\\"
_FINDING_MESSAGES = {
    "product_without_alias": "No POS alias: imports can only match this product by its exact SKU.",
    "product_without_supplier_terms": "No supplier terms: this product cannot be ordered from "
    "any supplier in later planning.",
    "no_current_supplier_terms": "Supplier terms exist but none applies today (expired or "
    "not started).",
    "supplier_without_terms": "This supplier has no product terms.",
}


def _escape_like(value: str) -> str:
    return (
        value.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )


T = TypeVar("T")


def _store(m: Any) -> Store:
    return Store(m["id"], m["tenant_id"], m["code"], m["name"], m["timezone"], m["created_at"])


def _product(m: Any) -> Product:
    return Product(
        m["id"], m["tenant_id"], m["sku"], m["name"], BaseUnit(m["base_unit"]), m["created_at"]
    )


def _conversion(m: Any) -> UnitConversion:
    return UnitConversion(m["product_id"], m["unit"], m["unit_label"], m["factor"], m["created_at"])


def _alias(m: Any) -> ProductAlias:
    return ProductAlias(
        m["id"],
        m["product_id"],
        m["source_system"],
        AliasKind(m["kind"]),
        m["value_normalized"],
        m["value_original"],
        m["created_at"],
    )


def _supplier(m: Any) -> Supplier:
    return Supplier(m["id"], m["tenant_id"], m["code"], m["name"], m["created_at"])


def _terms(m: Any) -> SupplierProductTerms:
    return SupplierProductTerms(
        id=m["id"],
        supplier_id=m["supplier_id"],
        product_id=m["product_id"],
        pack_size_base_qty=m["pack_size_base_qty"],
        moq_packs=m["moq_packs"],
        unit_cost_minor=m["unit_cost_minor"],
        currency=m["currency"],
        lead_time_days_min=m["lead_time_days_min"],
        lead_time_days_max=m["lead_time_days_max"],
        valid_from=m["valid_from"],
        valid_to=m["valid_to"],
        created_at=m["created_at"],
    )


class SqlCatalogRepository:
    def __init__(self, conn: Connection, tenant_id: UUID) -> None:
        self._conn = conn
        self._tenant_id = tenant_id

    def _one(self, stmt: Any, build: Callable[[Any], T]) -> T | None:
        row: Row[Any] | None = self._conn.execute(stmt).first()
        return build(row._mapping) if row is not None else None

    def _many(self, stmt: Any, build: Callable[[Any], T]) -> list[T]:
        return [build(r._mapping) for r in self._conn.execute(stmt)]

    def _insert(self, table: Table, **values: Any) -> None:
        self._conn.execute(insert(table).values(tenant_id=self._tenant_id, **values))

    # ---------------------------------------------------------------- stores
    def add_store(self, s: Store) -> None:
        self._insert(
            store, id=s.id, code=s.code, name=s.name, timezone=s.timezone, created_at=s.created_at
        )

    def get_store(self, store_id: UUID) -> Store | None:
        t = store.c
        return self._one(
            select(store).where(t.tenant_id == self._tenant_id, t.id == store_id), _store
        )

    def find_store_by_code(self, code: str) -> Store | None:
        t = store.c
        return self._one(
            select(store).where(t.tenant_id == self._tenant_id, t.code == code), _store
        )

    def list_stores(self, after: str | None, limit: int) -> list[Store]:
        t = store.c
        stmt = select(store).where(t.tenant_id == self._tenant_id)
        if after is not None:
            stmt = stmt.where(t.code > after)
        return self._many(stmt.order_by(t.code).limit(limit), _store)

    # ---------------------------------------------------------------- products
    def add_product(self, p: Product) -> None:
        self._insert(
            product,
            id=p.id,
            sku=p.sku,
            name=p.name,
            base_unit=p.base_unit.value,
            created_at=p.created_at,
        )

    def get_product(self, product_id: UUID) -> Product | None:
        t = product.c
        return self._one(
            select(product).where(t.tenant_id == self._tenant_id, t.id == product_id), _product
        )

    def find_product_by_sku(self, sku: str) -> Product | None:
        t = product.c
        return self._one(
            select(product).where(t.tenant_id == self._tenant_id, t.sku == sku), _product
        )

    def list_products(
        self, after: str | None, limit: int, query: str | None = None
    ) -> list[Product]:
        t = product.c
        stmt = select(product).where(t.tenant_id == self._tenant_id)
        if after is not None:
            stmt = stmt.where(t.sku > after)
        if query:
            # Case-insensitive "contains" on SKU, name and normalized aliases. LIKE
            # wildcards in the user's text are escaped; the value is a bound parameter.
            contains = f"%{_escape_like(query)}%"
            alias_contains = f"%{_escape_like(normalize_text(query))}%"
            a = product_alias.c
            stmt = stmt.where(
                or_(
                    t.sku.ilike(contains, escape=_LIKE_ESCAPE),
                    t.name.ilike(contains, escape=_LIKE_ESCAPE),
                    exists().where(
                        and_(
                            a.tenant_id == t.tenant_id,
                            a.product_id == t.id,
                            a.value_normalized.like(alias_contains, escape=_LIKE_ESCAPE),
                        )
                    ),
                )
            )
        return self._many(stmt.order_by(t.sku).limit(limit), _product)

    def products_exist(self, product_ids: list[UUID]) -> set[UUID]:
        t = product.c
        rows = self._conn.execute(
            select(t.id).where(t.tenant_id == self._tenant_id, t.id.in_(product_ids))
        )
        return set(rows.scalars())

    # ---------------------------------------------------------------- units
    def add_conversion(self, c: UnitConversion) -> None:
        self._insert(
            unit_conversion,
            product_id=c.product_id,
            unit=c.unit,
            unit_label=c.unit_label,
            factor=c.factor,
            created_at=c.created_at,
        )

    def get_conversion(self, product_id: UUID, unit: str) -> UnitConversion | None:
        t = unit_conversion.c
        return self._one(
            select(unit_conversion).where(
                t.tenant_id == self._tenant_id, t.product_id == product_id, t.unit == unit
            ),
            _conversion,
        )

    def list_conversions(self, product_id: UUID) -> list[UnitConversion]:
        t = unit_conversion.c
        return self._many(
            select(unit_conversion)
            .where(t.tenant_id == self._tenant_id, t.product_id == product_id)
            .order_by(t.unit),
            _conversion,
        )

    # ---------------------------------------------------------------- aliases
    def add_alias(self, a: ProductAlias) -> None:
        self._insert(
            product_alias,
            id=a.id,
            product_id=a.product_id,
            source_system=a.source_system,
            kind=a.kind.value,
            value_normalized=a.value_normalized,
            value_original=a.value_original,
            created_at=a.created_at,
        )

    def find_alias(self, source_system: str, kind: AliasKind, value: str) -> ProductAlias | None:
        t = product_alias.c
        return self._one(
            select(product_alias).where(
                t.tenant_id == self._tenant_id,
                t.source_system == source_system,
                t.kind == kind.value,
                t.value_normalized == value,
            ),
            _alias,
        )

    def list_aliases(self, product_id: UUID) -> list[ProductAlias]:
        t = product_alias.c
        return self._many(
            select(product_alias)
            .where(t.tenant_id == self._tenant_id, t.product_id == product_id)
            .order_by(t.source_system, t.kind, t.value_normalized),
            _alias,
        )

    # ---------------------------------------------------------------- suppliers
    def add_supplier(self, s: Supplier) -> None:
        self._insert(supplier, id=s.id, code=s.code, name=s.name, created_at=s.created_at)

    def get_supplier(self, supplier_id: UUID) -> Supplier | None:
        t = supplier.c
        return self._one(
            select(supplier).where(t.tenant_id == self._tenant_id, t.id == supplier_id),
            _supplier,
        )

    def find_supplier_by_code(self, code: str) -> Supplier | None:
        t = supplier.c
        return self._one(
            select(supplier).where(t.tenant_id == self._tenant_id, t.code == code), _supplier
        )

    def list_suppliers(self, after: str | None, limit: int) -> list[Supplier]:
        t = supplier.c
        stmt = select(supplier).where(t.tenant_id == self._tenant_id)
        if after is not None:
            stmt = stmt.where(t.code > after)
        return self._many(stmt.order_by(t.code).limit(limit), _supplier)

    def add_terms(self, x: SupplierProductTerms) -> None:
        self._insert(
            supplier_product_terms,
            id=x.id,
            supplier_id=x.supplier_id,
            product_id=x.product_id,
            pack_size_base_qty=x.pack_size_base_qty,
            moq_packs=x.moq_packs,
            unit_cost_minor=x.unit_cost_minor,
            currency=x.currency,
            lead_time_days_min=x.lead_time_days_min,
            lead_time_days_max=x.lead_time_days_max,
            valid_from=x.valid_from,
            valid_to=x.valid_to,
            created_at=x.created_at,
        )

    def list_terms(self, supplier_id: UUID) -> list[SupplierProductTerms]:
        t = supplier_product_terms.c
        return self._many(
            select(supplier_product_terms)
            .where(t.tenant_id == self._tenant_id, t.supplier_id == supplier_id)
            .order_by(t.product_id, t.valid_from),
            _terms,
        )

    def lock_supplier_product(self, supplier_id: UUID, product_id: UUID) -> None:
        key = zlib.crc32(self._tenant_id.bytes + supplier_id.bytes + product_id.bytes) - 2**31
        self._conn.execute(select(func.pg_advisory_xact_lock(_CATALOG_LOCK_CLASS, key)))

    # ---------------------------------------------------------------- read models
    def list_terms_for_product(self, product_id: UUID) -> list[ProductTermsView]:
        x, s = supplier_product_terms.c, supplier.c
        rows = self._conn.execute(
            select(
                supplier_product_terms, s.code.label("supplier_code"), s.name.label("supplier_name")
            )
            .join(supplier, and_(s.tenant_id == x.tenant_id, s.id == x.supplier_id))
            .where(x.tenant_id == self._tenant_id, x.product_id == product_id)
            .order_by(s.code, x.valid_from)
        )
        return [
            ProductTermsView(_terms(r._mapping), r.supplier_code, r.supplier_name) for r in rows
        ]

    def summary(self) -> CatalogSummary:
        row = self._conn.execute(
            text(
                "SELECT"
                " (SELECT count(*) FROM catalog.store WHERE tenant_id = :t) AS stores,"
                " (SELECT count(*) FROM catalog.product WHERE tenant_id = :t) AS products,"
                " (SELECT count(*) FROM catalog.supplier WHERE tenant_id = :t) AS suppliers,"
                " (SELECT count(*) FROM catalog.product_alias WHERE tenant_id = :t) AS aliases,"
                " (SELECT count(*) FROM catalog.unit_conversion WHERE tenant_id = :t) AS convs,"
                " (SELECT count(*) FROM catalog.supplier_product_terms WHERE tenant_id = :t)"
                "   AS terms,"
                " (SELECT count(*) FROM catalog.product p WHERE p.tenant_id = :t AND NOT EXISTS"
                "   (SELECT 1 FROM catalog.product_alias a WHERE a.tenant_id = p.tenant_id"
                "    AND a.product_id = p.id)) AS no_alias,"
                " (SELECT count(*) FROM catalog.product p WHERE p.tenant_id = :t AND NOT EXISTS"
                "   (SELECT 1 FROM catalog.supplier_product_terms x WHERE x.tenant_id ="
                "    p.tenant_id AND x.product_id = p.id)) AS no_terms"
            ),
            {"t": self._tenant_id},
        ).one()
        return CatalogSummary(
            stores=row.stores,
            products=row.products,
            suppliers=row.suppliers,
            aliases=row.aliases,
            unit_conversions=row.convs,
            supplier_terms=row.terms,
            products_without_alias=row.no_alias,
            products_without_supplier_terms=row.no_terms,
        )

    def findings(self, today: date, limit: int) -> list[CatalogFinding]:
        rows = self._conn.execute(
            text(
                "SELECT code, severity, entity_type, entity_id, label FROM ("
                " SELECT 'product_without_alias' AS code, 'info' AS severity,"
                "  'product' AS entity_type, p.id AS entity_id, p.sku AS label"
                "  FROM catalog.product p WHERE p.tenant_id = :t AND NOT EXISTS"
                "   (SELECT 1 FROM catalog.product_alias a WHERE a.tenant_id = p.tenant_id"
                "    AND a.product_id = p.id)"
                " UNION ALL"
                " SELECT 'product_without_supplier_terms', 'info', 'product', p.id, p.sku"
                "  FROM catalog.product p WHERE p.tenant_id = :t AND NOT EXISTS"
                "   (SELECT 1 FROM catalog.supplier_product_terms x WHERE"
                "    x.tenant_id = p.tenant_id AND x.product_id = p.id)"
                " UNION ALL"
                " SELECT 'no_current_supplier_terms', 'warning', 'product', p.id, p.sku"
                "  FROM catalog.product p WHERE p.tenant_id = :t"
                "   AND EXISTS (SELECT 1 FROM catalog.supplier_product_terms x WHERE"
                "    x.tenant_id = p.tenant_id AND x.product_id = p.id)"
                "   AND NOT EXISTS (SELECT 1 FROM catalog.supplier_product_terms x WHERE"
                "    x.tenant_id = p.tenant_id AND x.product_id = p.id"
                "    AND x.valid_from <= :today AND (x.valid_to IS NULL OR x.valid_to >= :today))"
                " UNION ALL"
                " SELECT 'supplier_without_terms', 'info', 'supplier', s.id, s.code"
                "  FROM catalog.supplier s WHERE s.tenant_id = :t AND NOT EXISTS"
                "   (SELECT 1 FROM catalog.supplier_product_terms x WHERE"
                "    x.tenant_id = s.tenant_id AND x.supplier_id = s.id)"
                ") f ORDER BY (severity = 'warning') DESC, code, label LIMIT :n"
            ),
            {"t": self._tenant_id, "today": today, "n": limit},
        )
        return [
            CatalogFinding(
                r.code, r.severity, r.entity_type, r.entity_id, r.label, _FINDING_MESSAGES[r.code]
            )
            for r in rows
        ]

    # ---------------------------------------------------------------- snapshot
    def snapshot(self) -> CatalogSnapshot:
        conversions: dict[UUID, dict[str, Any]] = {}
        uc = unit_conversion.c
        for row in self._conn.execute(
            select(uc.product_id, uc.unit, uc.factor).where(uc.tenant_id == self._tenant_id)
        ):
            conversions.setdefault(row.product_id, {})[row.unit] = row.factor
        products: dict[UUID, SnapshotProduct] = {}
        sku_index: dict[str, UUID] = {}
        pc = product.c
        for row in self._conn.execute(
            select(pc.id, pc.sku, pc.base_unit).where(pc.tenant_id == self._tenant_id)
        ):
            products[row.id] = SnapshotProduct(
                row.id, row.sku, BaseUnit(row.base_unit), conversions.get(row.id, {})
            )
            sku_index[row.sku] = row.id
        ac = product_alias.c
        aliases = {
            (row.source_system, AliasKind(row.kind), row.value_normalized): row.product_id
            for row in self._conn.execute(
                select(ac.source_system, ac.kind, ac.value_normalized, ac.product_id).where(
                    ac.tenant_id == self._tenant_id
                )
            )
        }
        return CatalogSnapshot(products, sku_index, aliases)
