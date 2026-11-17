"""SQL adapter for ``CatalogRepository`` (SQLAlchemy Core).

Queries filter on ``tenant_id`` explicitly; PostgreSQL RLS enforces the same.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable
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
    func,
    insert,
    select,
)

from memreda.catalog.api import (
    AliasKind,
    BaseUnit,
    CatalogSnapshot,
    Product,
    ProductAlias,
    SnapshotProduct,
    Store,
    Supplier,
    SupplierProductTerms,
    UnitConversion,
)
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

    def list_products(self, after: str | None, limit: int) -> list[Product]:
        t = product.c
        stmt = select(product).where(t.tenant_id == self._tenant_id)
        if after is not None:
            stmt = stmt.where(t.sku > after)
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
