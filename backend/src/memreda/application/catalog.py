"""Catalog use cases. Each call is one unit of work scoped to the actor's tenant."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from memreda.application.common import (
    READ_ROLES,
    WRITE_ROLES,
    Conflict,
    Invalid,
    NotFound,
    page_size,
    require_roles,
)
from memreda.application.unit_of_work import CatalogPorts, UnitOfWork
from memreda.catalog.api import (
    DEFAULT_CURRENCY,
    DEFAULT_TIMEZONE,
    AliasKind,
    BaseUnit,
    CatalogFinding,
    CatalogRuleViolation,
    CatalogSummary,
    Product,
    ProductAlias,
    ProductTermsView,
    Store,
    Supplier,
    SupplierProductTerms,
    TermsValidity,
    TermsWindow,
    UnitConversion,
    normalize_text,
    normalize_unit,
    parse_factor,
    terms_validity,
    validate_code,
    validate_name,
    validate_supplier_terms,
    validate_timezone,
)
from memreda.core.clock import Clock
from memreda.core.identity import Actor


@dataclass(frozen=True, slots=True)
class NewStore:
    code: str
    name: str
    timezone: str = DEFAULT_TIMEZONE


@dataclass(frozen=True, slots=True)
class NewProduct:
    sku: str
    name: str
    base_unit: str


@dataclass(frozen=True, slots=True)
class NewTerms:
    product_id: UUID
    pack_size_base_qty: str
    moq_packs: int
    unit_cost_minor: int
    lead_time_days_min: int
    lead_time_days_max: int
    valid_from: date
    valid_to: date | None = None
    currency: str = DEFAULT_CURRENCY


class CatalogService:
    def __init__(
        self, uow: UnitOfWork[CatalogPorts], clock: Clock, new_id: Callable[[], UUID] = uuid4
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._new_id = new_id

    # ---------------------------------------------------------------- stores
    def create_store(self, actor: Actor, cmd: NewStore) -> Store:
        require_roles(actor, WRITE_ROLES)
        code = validate_code(cmd.code.strip(), field="store_code")
        store = Store(
            id=self._new_id(),
            tenant_id=actor.tenant_id,
            code=code,
            name=validate_name(cmd.name),
            timezone=validate_timezone(cmd.timezone),
            created_at=self._clock.now(),
        )
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.find_store_by_code(code) is not None:
                raise Conflict("duplicate_store_code", "Store code already exists")
            tx.catalog.add_store(store)
        return store

    def get_store(self, actor: Actor, store_id: UUID) -> Store:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            store = tx.catalog.get_store(store_id)
        if store is None:
            raise NotFound("store")
        return store

    def list_stores(self, actor: Actor, after: str | None, limit: int) -> list[Store]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            return tx.catalog.list_stores(after, page_size(limit))

    # ---------------------------------------------------------------- products
    def create_product(self, actor: Actor, cmd: NewProduct) -> Product:
        require_roles(actor, WRITE_ROLES)
        sku = validate_code(cmd.sku.strip(), field="sku")
        try:
            base_unit = BaseUnit(normalize_unit(cmd.base_unit))
        except ValueError:
            raise CatalogRuleViolation(
                "invalid_base_unit", "base_unit must be one of: " + ", ".join(BaseUnit)
            ) from None
        product = Product(
            id=self._new_id(),
            tenant_id=actor.tenant_id,
            sku=sku,
            name=validate_name(cmd.name),
            base_unit=base_unit,
            created_at=self._clock.now(),
        )
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.find_product_by_sku(sku) is not None:
                raise Conflict("duplicate_sku", "SKU already exists")
            tx.catalog.add_product(product)
        return product

    def get_product(self, actor: Actor, product_id: UUID) -> Product:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            product = tx.catalog.get_product(product_id)
        if product is None:
            raise NotFound("product")
        return product

    def list_products(
        self, actor: Actor, after: str | None, limit: int, query: str | None = None
    ) -> list[Product]:
        require_roles(actor, READ_ROLES)
        cleaned = " ".join(query.split()) if query else None
        if cleaned is not None and len(cleaned) > 100:
            raise Invalid("invalid_query", "Search text is limited to 100 characters")
        with self._uow.transaction(actor.tenant_id) as tx:
            return tx.catalog.list_products(after, page_size(limit), cleaned or None)

    def summary(self, actor: Actor) -> CatalogSummary:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            return tx.catalog.summary()

    def findings(self, actor: Actor) -> list[CatalogFinding]:
        require_roles(actor, READ_ROLES)
        # Terms validity is a business date; terms are not tied to a store, so the
        # default store timezone decides what "today" means.
        today = self._clock.now().astimezone(ZoneInfo(DEFAULT_TIMEZONE)).date()
        with self._uow.transaction(actor.tenant_id) as tx:
            return tx.catalog.findings(today, 500)

    def product_terms(
        self, actor: Actor, product_id: UUID
    ) -> tuple[date, list[tuple[ProductTermsView, TermsValidity]]]:
        require_roles(actor, READ_ROLES)
        today = self._clock.now().astimezone(ZoneInfo(DEFAULT_TIMEZONE)).date()
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_product(product_id) is None:
                raise NotFound("product")
            views = tx.catalog.list_terms_for_product(product_id)
        return today, [
            (v, terms_validity(TermsWindow(v.terms.valid_from, v.terms.valid_to), today))
            for v in views
        ]

    def add_unit_conversion(
        self, actor: Actor, product_id: UUID, unit: str, factor: str
    ) -> UnitConversion:
        require_roles(actor, WRITE_ROLES)
        normalized = normalize_unit(unit)
        if not normalized or len(normalized) > 32:
            raise CatalogRuleViolation("invalid_unit", "unit must be 1-32 characters")
        parsed = parse_factor(factor)
        with self._uow.transaction(actor.tenant_id) as tx:
            product = tx.catalog.get_product(product_id)
            if product is None:
                raise NotFound("product")
            if normalized == product.base_unit.value:
                raise CatalogRuleViolation(
                    "base_unit_conversion_forbidden", "The base unit's factor is always 1"
                )
            existing = tx.catalog.get_conversion(product_id, normalized)
            if existing is not None:
                if existing.factor == parsed:
                    return existing  # idempotent repeat
                raise Conflict(
                    "conversion_conflict",
                    "A different factor is already defined for this unit",
                    existing_factor=str(existing.factor),
                )
            conversion = UnitConversion(
                product_id, normalized, unit.strip(), parsed, self._clock.now()
            )
            tx.catalog.add_conversion(conversion)
        return conversion

    def list_unit_conversions(self, actor: Actor, product_id: UUID) -> list[UnitConversion]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_product(product_id) is None:
                raise NotFound("product")
            return tx.catalog.list_conversions(product_id)

    # ---------------------------------------------------------------- aliases
    def add_alias(
        self, actor: Actor, product_id: UUID, source_system: str, kind: str, value: str
    ) -> tuple[ProductAlias, bool]:
        """Return (alias, created). Same normalized value for the same product is a no-op."""
        require_roles(actor, WRITE_ROLES)
        system = normalize_text(source_system)
        normalized = normalize_text(value)
        if not system or len(system) > 64:
            raise CatalogRuleViolation("invalid_source_system", "source_system is 1-64 chars")
        if not normalized or len(normalized) > 200:
            raise CatalogRuleViolation("invalid_alias_value", "alias value is 1-200 chars")
        try:
            alias_kind = AliasKind(kind)
        except ValueError:
            raise CatalogRuleViolation("invalid_alias_kind", "kind is 'code' or 'name'") from None
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_product(product_id) is None:
                raise NotFound("product")
            existing = tx.catalog.find_alias(system, alias_kind, normalized)
            if existing is not None:
                if existing.product_id == product_id:
                    return existing, False
                raise Conflict(
                    "alias_conflict",
                    "This alias already resolves to a different product",
                    existing_product_id=str(existing.product_id),
                )
            alias = ProductAlias(
                id=self._new_id(),
                product_id=product_id,
                source_system=system,
                kind=alias_kind,
                value_normalized=normalized,
                value_original=value,
                created_at=self._clock.now(),
            )
            tx.catalog.add_alias(alias)
        return alias, True

    def list_aliases(self, actor: Actor, product_id: UUID) -> list[ProductAlias]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_product(product_id) is None:
                raise NotFound("product")
            return tx.catalog.list_aliases(product_id)

    # ---------------------------------------------------------------- suppliers
    def create_supplier(self, actor: Actor, code: str, name: str) -> Supplier:
        require_roles(actor, WRITE_ROLES)
        clean_code = validate_code(code.strip(), field="supplier_code")
        supplier = Supplier(
            self._new_id(), actor.tenant_id, clean_code, validate_name(name), self._clock.now()
        )
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.find_supplier_by_code(clean_code) is not None:
                raise Conflict("duplicate_supplier_code", "Supplier code already exists")
            tx.catalog.add_supplier(supplier)
        return supplier

    def list_suppliers(self, actor: Actor, after: str | None, limit: int) -> list[Supplier]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            return tx.catalog.list_suppliers(after, page_size(limit))

    def add_supplier_terms(
        self, actor: Actor, supplier_id: UUID, cmd: NewTerms
    ) -> SupplierProductTerms:
        require_roles(actor, WRITE_ROLES)
        try:
            pack = parse_factor(cmd.pack_size_base_qty)
        except CatalogRuleViolation:
            raise CatalogRuleViolation("invalid_pack_size", "Pack size must be > 0") from None
        window = TermsWindow(cmd.valid_from, cmd.valid_to)
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_supplier(supplier_id) is None:
                raise NotFound("supplier")
            product = tx.catalog.get_product(cmd.product_id)
            if product is None:
                raise NotFound("product")
            validate_supplier_terms(
                pack_size_base_qty=pack,
                base_unit=product.base_unit,
                moq_packs=cmd.moq_packs,
                unit_cost_minor=cmd.unit_cost_minor,
                currency=cmd.currency,
                lead_time_days_min=cmd.lead_time_days_min,
                lead_time_days_max=cmd.lead_time_days_max,
                window=window,
            )
            tx.catalog.lock_supplier_product(supplier_id, cmd.product_id)
            for other in tx.catalog.list_terms(supplier_id):
                if other.product_id == cmd.product_id and window.overlaps(
                    TermsWindow(other.valid_from, other.valid_to)
                ):
                    raise Conflict(
                        "terms_overlap",
                        "Terms for this supplier and product already cover these dates",
                        existing_terms_id=str(other.id),
                    )
            terms = SupplierProductTerms(
                id=self._new_id(),
                supplier_id=supplier_id,
                product_id=cmd.product_id,
                pack_size_base_qty=pack,
                moq_packs=cmd.moq_packs,
                unit_cost_minor=cmd.unit_cost_minor,
                currency=cmd.currency,
                lead_time_days_min=cmd.lead_time_days_min,
                lead_time_days_max=cmd.lead_time_days_max,
                valid_from=cmd.valid_from,
                valid_to=cmd.valid_to,
                created_at=self._clock.now(),
            )
            tx.catalog.add_terms(terms)
        return terms

    def list_supplier_terms(self, actor: Actor, supplier_id: UUID) -> list[SupplierProductTerms]:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_supplier(supplier_id) is None:
                raise NotFound("supplier")
            return tx.catalog.list_terms(supplier_id)
