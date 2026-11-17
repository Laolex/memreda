"""Coverage claims: the only way a date without rows becomes an observed zero.

A claim says "this file reports every sale of every product at this store on
these dates". It is refused whenever it could turn unknown data into a zero
(invariant I-D5), and whenever it would contradict other committed data.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from memreda.core.errors import DomainError
from memreda.ingestion.domain.profile import DatasetKind

MAX_COVERAGE_DAYS = 366


@dataclass(frozen=True, slots=True)
class CoverageClaim:
    start_date: date
    end_date: date

    def contains(self, d: date) -> bool:
        return self.start_date <= d <= self.end_date

    def overlaps(self, start: date, end: date) -> bool:
        return self.start_date <= end and start <= self.end_date

    @property
    def days(self) -> int:
        return (self.end_date - self.start_date).days + 1


class CoverageRejected(DomainError):
    def __init__(self, code: str, detail: str, **extensions: Any) -> None:
        super().__init__(code, 422, "Coverage claim refused", detail, **extensions)


def check_coverage_claim(
    claim: CoverageClaim,
    *,
    kind: DatasetKind,
    today: date,
    rejected_dates: Iterable[date],
    rejected_rows_without_date: int,
    active_coverage: Iterable[tuple[date, date]],
    other_batches_with_sales: Iterable[date],
) -> None:
    if not kind.is_sales:
        raise CoverageRejected("coverage_on_inventory", "Coverage applies to sales data only")
    if claim.start_date > claim.end_date:
        raise CoverageRejected("invalid_coverage_range", "start_date is after end_date")
    if claim.end_date > today:
        raise CoverageRejected("invalid_coverage_range", "Coverage cannot include future dates")
    if claim.days > MAX_COVERAGE_DAYS:
        raise CoverageRejected(
            "invalid_coverage_range", f"Coverage is limited to {MAX_COVERAGE_DAYS} days"
        )
    if rejected_rows_without_date:
        raise CoverageRejected(
            "coverage_blocked_by_rejections",
            "Some rejected rows have no readable date, so no date can be called complete",
            rejected_rows_without_date=rejected_rows_without_date,
        )
    blocked = sorted(d for d in rejected_dates if claim.contains(d))
    if blocked:
        raise CoverageRejected(
            "coverage_blocked_by_rejections",
            "Rejected rows fall on dates inside the claim; those dates are not complete",
            blocked_dates=[d.isoformat() for d in blocked[:50]],
            blocked_date_count=len(blocked),
        )
    for start, end in active_coverage:
        if claim.overlaps(start, end):
            raise CoverageRejected(
                "coverage_overlap",
                "Another batch already claims coverage of some of these dates",
                existing_start=start.isoformat(),
                existing_end=end.isoformat(),
            )
    shared = sorted(d for d in other_batches_with_sales if claim.contains(d))
    if shared:
        raise CoverageRejected(
            "coverage_overlaps_other_data",
            "Other batches have sales on these dates, so this file is not the complete record",
            dates=[d.isoformat() for d in shared[:50]],
        )
