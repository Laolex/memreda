"""Fold committed observations into one daily entry per (product, date). Pure.

Status rules (invariant I-D5):

* ``observed``      one or more active sales observations; quantity is their exact sum.
* ``observed_zero`` no observation, and an active coverage claim includes the date.
* ``missing``       neither. Quantity is ``None``; it is never reported as 0.

Stock evidence is reported, never inferred (ADR 0004). A date is flagged
``possibly_censored`` only when an active inventory snapshot on that date
shows zero on hand. Sales are an observation of demand; this module never
produces a demand value.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Literal
from uuid import UUID

from memreda.core.decimal import DECIMAL_CONTEXT


class DailySalesStatus(StrEnum):
    OBSERVED = "observed"
    OBSERVED_ZERO = "observed_zero"
    MISSING = "missing"


class CensoringFlag(StrEnum):
    POSSIBLY_CENSORED = "possibly_censored"  # a zero on-hand snapshot exists that day
    NO_STOCKOUT_OBSERVED = "no_stockout_observed"  # snapshots exist, none show zero
    NO_INVENTORY_EVIDENCE = "no_inventory_evidence"  # no snapshot that day


@dataclass(frozen=True, slots=True)
class SalesAggregate:
    product_id: UUID
    business_date: date
    quantity_base_qty: Decimal
    observation_count: int
    has_daily_row: bool
    batch_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class InventoryEvidence:
    product_id: UUID
    business_date: date
    snapshots: int
    zero_on_hand_snapshots: int


@dataclass(frozen=True, slots=True)
class DailySalesEntry:
    product_id: UUID
    business_date: date
    status: DailySalesStatus
    quantity_base_qty: Decimal | None  # None iff MISSING
    value_kind: Literal["observed", "derived"] | None
    observation_count: int
    batch_ids: tuple[UUID, ...]
    inventory_snapshots: int
    zero_on_hand_snapshots: int
    censoring: CensoringFlag
    # Set only for OBSERVED_ZERO produced by a coverage claim: the batch that made the claim.
    # An explicit zero row has batch_ids instead. Provenance for forecasting (ADR 0006).
    coverage_batch_id: UUID | None = None


def date_range(start: date, end: date) -> Iterator[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def fold_daily_sales(
    *,
    product_ids: Iterable[UUID],
    start: date,
    end: date,
    aggregates: Iterable[SalesAggregate],
    coverage: Iterable[tuple[date, date]],
    inventory: Iterable[InventoryEvidence],
    coverage_batches: Iterable[tuple[date, date, UUID]] = (),
) -> list[DailySalesEntry]:
    sales = {(a.product_id, a.business_date): a for a in aggregates}
    stock = {(i.product_id, i.business_date): i for i in inventory}
    ranges = list(coverage)
    claims = sorted(coverage_batches, key=lambda c: (c[0], c[1], str(c[2])))
    entries: list[DailySalesEntry] = []
    for product_id in product_ids:
        for day in date_range(start, end):
            evidence = stock.get((product_id, day))
            snapshots = evidence.snapshots if evidence else 0
            zeros = evidence.zero_on_hand_snapshots if evidence else 0
            if zeros:
                censoring = CensoringFlag.POSSIBLY_CENSORED
            elif snapshots:
                censoring = CensoringFlag.NO_STOCKOUT_OBSERVED
            else:
                censoring = CensoringFlag.NO_INVENTORY_EVIDENCE
            agg = sales.get((product_id, day))
            if agg is not None:
                single_daily = agg.has_daily_row and agg.observation_count == 1
                entries.append(
                    DailySalesEntry(
                        product_id,
                        day,
                        DailySalesStatus.OBSERVED,
                        agg.quantity_base_qty,
                        "observed" if single_daily else "derived",
                        agg.observation_count,
                        agg.batch_ids,
                        snapshots,
                        zeros,
                        censoring,
                    )
                )
            elif any(s <= day <= e for s, e in ranges):
                claimed_by = next((b for s, e, b in claims if s <= day <= e), None)
                entries.append(
                    DailySalesEntry(
                        product_id,
                        day,
                        DailySalesStatus.OBSERVED_ZERO,
                        Decimal(0),
                        "derived",
                        0,
                        (),
                        snapshots,
                        zeros,
                        censoring,
                        claimed_by,
                    )
                )
            else:
                entries.append(
                    DailySalesEntry(
                        product_id,
                        day,
                        DailySalesStatus.MISSING,
                        None,
                        None,
                        0,
                        (),
                        snapshots,
                        zeros,
                        censoring,
                    )
                )
    return entries


def total(entries: Iterable[DailySalesEntry]) -> Decimal:
    """Exact sum of known quantities. Missing entries are excluded, not counted as 0."""
    result = Decimal(0)
    with localcontext(DECIMAL_CONTEXT):
        for e in entries:
            if e.quantity_base_qty is not None:
                result += e.quantity_base_qty
    return result
