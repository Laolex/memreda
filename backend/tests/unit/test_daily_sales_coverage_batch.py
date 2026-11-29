"""Coverage-derived zeros name the claim that made them (provenance for forecasting)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

from memreda.ingestion.domain.daily_sales import (
    DailySalesStatus,
    SalesAggregate,
    fold_daily_sales,
)

P = UUID(int=1)
CLAIM = UUID(int=77)
ROW_BATCH = UUID(int=5)


def fold(*, aggregates: list[SalesAggregate]) -> dict[date, object]:
    entries = fold_daily_sales(
        product_ids=[P],
        start=date(2026, 2, 1),
        end=date(2026, 2, 4),
        aggregates=aggregates,
        coverage=[(date(2026, 2, 1), date(2026, 2, 3))],
        coverage_batches=[(date(2026, 2, 1), date(2026, 2, 3), CLAIM)],
        inventory=[],
    )
    return {e.business_date: e for e in entries}


def test_a_covered_zero_names_the_claiming_batch_and_a_sale_or_gap_does_not() -> None:
    by_day = fold(
        aggregates=[SalesAggregate(P, date(2026, 2, 1), Decimal(3), 1, True, (ROW_BATCH,))]
    )
    sale, covered, gap = (
        by_day[date(2026, 2, 1)],
        by_day[date(2026, 2, 2)],
        by_day[date(2026, 2, 4)],
    )
    assert (sale.status, sale.coverage_batch_id, sale.batch_ids) == (  # type: ignore[attr-defined]
        DailySalesStatus.OBSERVED,
        None,
        (ROW_BATCH,),
    )
    assert (covered.status, covered.coverage_batch_id) == (  # type: ignore[attr-defined]
        DailySalesStatus.OBSERVED_ZERO,
        CLAIM,
    )
    assert (gap.status, gap.coverage_batch_id) == (DailySalesStatus.MISSING, None)  # type: ignore[attr-defined]


def test_an_explicit_zero_row_inside_a_claim_is_observed_not_claimed() -> None:
    by_day = fold(
        aggregates=[SalesAggregate(P, date(2026, 2, 2), Decimal(0), 1, True, (ROW_BATCH,))]
    )
    zero = by_day[date(2026, 2, 2)]
    assert zero.status is DailySalesStatus.OBSERVED  # type: ignore[attr-defined]
    assert zero.coverage_batch_id is None  # type: ignore[attr-defined]
