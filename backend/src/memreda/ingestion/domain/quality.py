"""Data-quality aggregation over daily sales entries (pure).

Counts how many product-days are observed, observed-zero and missing, and where sales
may be censored by a stockout. It never reports a missing day as zero and never
estimates anything: it only counts what ``fold_daily_sales`` classified.

Invariant (I-D18): for every product and for the totals,
``observed + observed_zero + missing == product_days``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from uuid import UUID

from memreda.ingestion.domain.daily_sales import CensoringFlag, DailySalesEntry, DailySalesStatus


@dataclass(slots=True)
class ProductQuality:
    product_id: UUID
    product_days: int = 0
    observed_days: int = 0
    observed_zero_days: int = 0
    missing_days: int = 0
    possibly_censored_days: int = 0  # days with a zero on-hand count, whatever the sales status
    censored_observed_days: int = 0  # ... and sales were observed: a lower bound on demand
    days_without_inventory_evidence: int = 0
    first_observed: date | None = None
    last_observed: date | None = None

    def add(self, entry: DailySalesEntry) -> None:
        self.product_days += 1
        if entry.status is DailySalesStatus.OBSERVED:
            self.observed_days += 1
            if self.first_observed is None or entry.business_date < self.first_observed:
                self.first_observed = entry.business_date
            if self.last_observed is None or entry.business_date > self.last_observed:
                self.last_observed = entry.business_date
        elif entry.status is DailySalesStatus.OBSERVED_ZERO:
            self.observed_zero_days += 1
        else:
            self.missing_days += 1
        if entry.censoring is CensoringFlag.POSSIBLY_CENSORED:
            self.possibly_censored_days += 1
            if entry.status is DailySalesStatus.OBSERVED:
                self.censored_observed_days += 1
        elif entry.censoring is CensoringFlag.NO_INVENTORY_EVIDENCE:
            self.days_without_inventory_evidence += 1


@dataclass(frozen=True, slots=True)
class QualityTotals:
    product_days: int
    observed_days: int
    observed_zero_days: int
    missing_days: int
    possibly_censored_days: int
    censored_observed_days: int
    days_without_inventory_evidence: int


@dataclass(frozen=True, slots=True)
class CensoredDay:
    product_id: UUID
    business_date: date
    status: DailySalesStatus
    quantity_base_qty: Decimal | None  # None when the day's sales are missing
    zero_on_hand_snapshots: int


@dataclass(slots=True)
class QualityAccumulator:
    """Feed entries one by one; memory is per product, not per product-day."""

    censored_sample_limit: int = 200
    products: dict[UUID, ProductQuality] = field(default_factory=dict)
    censored_days: list[CensoredDay] = field(default_factory=list)
    censored_days_total: int = 0

    def add(self, entry: DailySalesEntry) -> None:
        quality = self.products.get(entry.product_id)
        if quality is None:
            quality = self.products[entry.product_id] = ProductQuality(entry.product_id)
        quality.add(entry)
        if entry.censoring is CensoringFlag.POSSIBLY_CENSORED:
            self.censored_days_total += 1
            if len(self.censored_days) < self.censored_sample_limit:
                self.censored_days.append(
                    CensoredDay(
                        entry.product_id,
                        entry.business_date,
                        entry.status,
                        entry.quantity_base_qty,
                        entry.zero_on_hand_snapshots,
                    )
                )

    def add_all(self, entries: Iterable[DailySalesEntry]) -> None:
        for entry in entries:
            self.add(entry)

    def totals(self) -> QualityTotals:
        values = list(self.products.values())
        return QualityTotals(
            product_days=sum(p.product_days for p in values),
            observed_days=sum(p.observed_days for p in values),
            observed_zero_days=sum(p.observed_zero_days for p in values),
            missing_days=sum(p.missing_days for p in values),
            possibly_censored_days=sum(p.possibly_censored_days for p in values),
            censored_observed_days=sum(p.censored_observed_days for p in values),
            days_without_inventory_evidence=sum(p.days_without_inventory_evidence for p in values),
        )


@dataclass(frozen=True, slots=True)
class Limitation:
    """A caveat the data-quality screen must show next to the numbers."""

    code: str
    severity: str  # "info" | "warning"
    message: str


def limitations(
    totals: QualityTotals,
    *,
    products_truncated: bool,
    window_days: int,
    coverage_record_count: int,
    pending_batches: int,
) -> list[Limitation]:
    """Context-dependent caveats. The fixed, always-true caveats are listed by the UI."""
    found: list[Limitation] = []
    if totals.product_days == 0:
        found.append(
            Limitation("no_observations", "warning", "No sales have been committed for this store.")
        )
        return found
    if totals.missing_days:
        found.append(
            Limitation(
                "missing_days",
                "warning",
                f"{totals.missing_days} product-days have no data. They are unknown, not zero, "
                "and are excluded from any total.",
            )
        )
    if totals.observed_zero_days == 0 and coverage_record_count == 0:
        found.append(
            Limitation(
                "no_coverage_claims",
                "info",
                "No import claimed complete coverage, so no day can be called a true zero: "
                "every day without a row is missing.",
            )
        )
    if totals.days_without_inventory_evidence == totals.product_days:
        found.append(
            Limitation(
                "no_inventory_evidence",
                "warning",
                "No stock counts exist in this window, so stockouts cannot be assessed and "
                "no day can be flagged as possibly censored.",
            )
        )
    elif totals.days_without_inventory_evidence:
        share = totals.days_without_inventory_evidence * 100 // totals.product_days
        found.append(
            Limitation(
                "partial_inventory_evidence",
                "info",
                f"{share}% of product-days have no stock count; stockouts on those days "
                "would not be detected.",
            )
        )
    if totals.possibly_censored_days:
        found.append(
            Limitation(
                "possibly_censored",
                "warning",
                f"{totals.possibly_censored_days} product-days had a zero stock count. Sales on "
                "those days may understate demand (sales are not demand).",
            )
        )
    if products_truncated:
        found.append(
            Limitation(
                "products_truncated",
                "warning",
                "Only the first products (by SKU) are included; the numbers are partial.",
            )
        )
    if pending_batches:
        found.append(
            Limitation(
                "pending_batches",
                "info",
                f"{pending_batches} uploaded or validated batch(es) are not committed and are "
                "not part of this view.",
            )
        )
    if window_days >= 366:
        found.append(
            Limitation("window_capped", "info", "The window is limited to 366 days per request.")
        )
    return found
