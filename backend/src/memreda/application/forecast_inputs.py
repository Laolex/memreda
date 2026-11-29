"""Reading forecast inputs from ingestion, as known at one knowledge time.

Shared by the forecast preview and the backtests. The caller holds the store's shared lock
(``lock_store(..., exclusive=False)``) inside one transaction, so every read sees the same
committed data, and a fixed knowledge time gives a fixed answer (I-D11).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from memreda.application.ingestion import MAX_QUERY_DAYS, MAX_QUERY_PRODUCTS
from memreda.forecasting.api import Censoring, DayInput
from memreda.forecasting.api import InputStatus as ForecastInputStatus
from memreda.ingestion.api import ExposureFacts, IngestionRepository, fold_daily_sales


def read_day_inputs(
    ingestion: IngestionRepository,
    store_id: UUID,
    product_ids: Sequence[UUID],
    start: date,
    end: date,
    knowledge: datetime,
) -> dict[UUID, list[DayInput]]:
    """One ``DayInput`` per product and calendar date in ``[start, end]``, in date order.

    Reads in chunks of at most 366 days and 100 products (the read model's limits); all chunks
    use the same knowledge time. A missing day is an entry with status ``missing``, never absent.
    """
    out: dict[UUID, list[DayInput]] = {p: [] for p in product_ids}
    ids = list(dict.fromkeys(product_ids))
    for p0 in range(0, len(ids), MAX_QUERY_PRODUCTS):
        group = ids[p0 : p0 + MAX_QUERY_PRODUCTS]
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=MAX_QUERY_DAYS - 1))
            claims = ingestion.coverage_batches_as_of(store_id, chunk_start, chunk_end, knowledge)
            entries = fold_daily_sales(
                product_ids=group,
                start=chunk_start,
                end=chunk_end,
                aggregates=ingestion.sales_aggregates(
                    store_id, group, chunk_start, chunk_end, knowledge
                ),
                coverage=[(s, e) for s, e, _ in claims],
                coverage_batches=claims,
                inventory=ingestion.inventory_evidence(
                    store_id, group, chunk_start, chunk_end, knowledge
                ),
            )
            for entry in entries:
                out[entry.product_id].append(
                    DayInput(
                        date=entry.business_date,
                        status=ForecastInputStatus(entry.status.value),
                        quantity=entry.quantity_base_qty,
                        censoring=Censoring(entry.censoring.value),
                        snapshots=entry.inventory_snapshots,
                        zero_on_hand_snapshots=entry.zero_on_hand_snapshots,
                        batch_ids=tuple(entry.batch_ids),
                        coverage_batch_id=entry.coverage_batch_id,
                    )
                )
            chunk_start = chunk_end + timedelta(days=1)
    return out


def read_exposure(
    ingestion: IngestionRepository,
    store_id: UUID,
    product_ids: Sequence[UUID],
    up_to: date,
    knowledge: datetime,
) -> dict[UUID, tuple[date | None, date | None]]:
    """``(first positive sale, first positive stock count)`` per product, over all history."""
    facts: list[ExposureFacts] = ingestion.exposure_evidence(
        store_id, product_ids, up_to, knowledge
    )
    return {f.product_id: (f.first_positive_sale, f.first_positive_stock) for f in facts}
