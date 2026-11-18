"""Batch history as an ordered list of events (pure).

Events are derived from what is stored, never invented. Gaps are stated: the actor
who rejected an uncommitted batch is not recorded, so that event has ``by = None``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class HistoryEvent:
    type: str  # uploaded | validated | validation_failed | committed | retracted | rejected
    at: datetime
    by: str | None
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RunFacts:
    run_number: int
    outcome: str
    rows_total: int
    rows_accepted: int
    rows_rejected: int
    created_by: str
    created_at: datetime


def build_events(
    *,
    origin: str,
    state: str,
    original_filename: str | None,
    created_by: str,
    created_at: datetime,
    updated_at: datetime,
    committed_at: datetime | None,
    committed_by: str | None,
    runs: Sequence[RunFacts],
    retraction: tuple[datetime, str, str] | None,  # (recorded_at, by, reason)
) -> list[HistoryEvent]:
    events = [
        HistoryEvent(
            "uploaded",
            created_at,
            created_by,
            {"origin": origin, "original_filename": original_filename},
        )
    ]
    for run in runs:
        failed = run.outcome != "validated"
        events.append(
            HistoryEvent(
                "validation_failed" if failed else "validated",
                run.created_at,
                run.created_by,
                {
                    "run_number": run.run_number,
                    "rows_total": run.rows_total,
                    "rows_accepted": run.rows_accepted,
                    "rows_rejected": run.rows_rejected,
                },
            )
        )
    if committed_at is not None:
        events.append(HistoryEvent("committed", committed_at, committed_by, {}))
    if retraction is not None:
        recorded_at, by, reason = retraction
        events.append(HistoryEvent("retracted", recorded_at, by, {"reason": reason}))
    if state == "rejected":
        events.append(HistoryEvent("rejected", updated_at, None, {"actor": "not recorded"}))
    return sorted(events, key=lambda e: e.at)
