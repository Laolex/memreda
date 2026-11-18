"""Read models for the workspace screens: tenant context and the data-quality summary.

Nothing here writes. The data-quality summary reuses the same fold as ``daily_sales``
(``fold_daily_sales``), so a missing day is never counted as zero (I-D5, I-D18).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from memreda.application.common import (
    READ_ROLES,
    Invalid,
    NotFound,
    require_roles,
    resolve_knowledge_time,
)
from memreda.application.unit_of_work import UnitOfWork, WorkspacePorts
from memreda.catalog.api import Product, Store
from memreda.core.clock import Clock
from memreda.core.errors import DomainError
from memreda.core.identity import Actor
from memreda.core.tenancy import Tenant
from memreda.ingestion.api import (
    BatchRollupRow,
    CensoredDay,
    CoverageRecord,
    Limitation,
    Limits,
    ProductQuality,
    QualityAccumulator,
    QualityTotals,
    fold_daily_sales,
    limitations,
)

MAX_WINDOW_DAYS = 366
MAX_QUALITY_PRODUCTS = 500
PRODUCTS_PER_QUERY = 100


@dataclass(frozen=True, slots=True)
class MeView:
    actor: Actor
    tenant: Tenant
    limits: Limits
    server_time: datetime


@dataclass(frozen=True, slots=True)
class ProductQualityRow:
    product: Product
    quality: ProductQuality


@dataclass(frozen=True, slots=True)
class DataQualityView:
    as_of: datetime
    store: Store
    window: tuple[date, date] | None
    products_truncated: bool
    totals: QualityTotals
    products: list[ProductQualityRow]
    censored_days: list[CensoredDay]
    censored_days_total: int
    coverage_records: list[CoverageRecord]
    rollup: list[BatchRollupRow]
    pending_batches: int
    limitations: list[Limitation]


class TenantNotProvisioned(DomainError):
    def __init__(self) -> None:
        super().__init__(
            "tenant_not_provisioned",
            409,
            "This tenant has not been provisioned",
            "Ask an operator to create it: python -m memreda.admin create-tenant",
        )


class WorkspaceService:
    def __init__(self, uow: UnitOfWork[WorkspacePorts], clock: Clock, limits: Limits) -> None:
        self._uow = uow
        self._clock = clock
        self._limits = limits

    def me(self, actor: Actor) -> MeView:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            tenant = tx.tenants.get()
        if tenant is None:
            raise TenantNotProvisioned()
        return MeView(actor, tenant, self._limits, self._clock.now())

    def data_quality(
        self,
        actor: Actor,
        store_id: UUID,
        start: date | None,
        end: date | None,
        as_of: datetime | None,
    ) -> DataQualityView:
        require_roles(actor, READ_ROLES)
        knowledge = resolve_knowledge_time(self._clock.now(), as_of)
        if (start is None) != (end is None):
            raise Invalid("invalid_date_range", "from and to must be given together")
        if (
            start is not None
            and end is not None
            and (start > end or (end - start).days + 1 > MAX_WINDOW_DAYS)
        ):
            raise Invalid("invalid_date_range", f"from <= to, at most {MAX_WINDOW_DAYS} days")
        with self._uow.transaction(actor.tenant_id) as tx:
            store = tx.catalog.get_store(store_id)
            if store is None:
                raise NotFound("store")
            # Same discipline as daily_sales: wait for an in-flight commit of this store.
            tx.ingestion.lock_store(store_id, exclusive=False)
            window = (start, end) if start is not None and end is not None else None
            if window is None:
                extent = tx.ingestion.observed_extent(store_id, knowledge)
                if extent is not None:
                    first, last = extent
                    window = (max(first, last - timedelta(days=MAX_WINDOW_DAYS - 1)), last)
            fetched = tx.catalog.list_products(None, MAX_QUALITY_PRODUCTS + 1)
            truncated = len(fetched) > MAX_QUALITY_PRODUCTS
            products = fetched[:MAX_QUALITY_PRODUCTS]
            accumulator = QualityAccumulator()
            coverage: list[CoverageRecord] = []
            if window is not None and products:
                coverage = tx.ingestion.coverage_records_as_of(
                    store_id, window[0], window[1], knowledge
                )
                ranges = [(c.start_date, c.end_date) for c in coverage]
                for offset in range(0, len(products), PRODUCTS_PER_QUERY):
                    ids = [p.id for p in products[offset : offset + PRODUCTS_PER_QUERY]]
                    accumulator.add_all(
                        fold_daily_sales(
                            product_ids=ids,
                            start=window[0],
                            end=window[1],
                            aggregates=tx.ingestion.sales_aggregates(
                                store_id, ids, window[0], window[1], knowledge
                            ),
                            coverage=ranges,
                            inventory=tx.ingestion.inventory_evidence(
                                store_id, ids, window[0], window[1], knowledge
                            ),
                        )
                    )
            rollup = tx.ingestion.batch_rollup_as_of(store_id, knowledge)
            pending = tx.ingestion.count_pending_batches(store_id)
        totals = accumulator.totals()
        rows = [
            ProductQualityRow(p, accumulator.products.get(p.id) or ProductQuality(p.id))
            for p in products
        ]
        window_days = (window[1] - window[0]).days + 1 if window else 0
        return DataQualityView(
            as_of=knowledge,
            store=store,
            window=window,
            products_truncated=truncated,
            totals=totals,
            products=rows,
            censored_days=accumulator.censored_days,
            censored_days_total=accumulator.censored_days_total,
            coverage_records=coverage,
            rollup=rollup,
            pending_batches=pending,
            limitations=limitations(
                totals,
                products_truncated=truncated,
                window_days=window_days,
                coverage_record_count=len(coverage),
                pending_batches=pending,
            ),
        )
