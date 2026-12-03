"""SYNTHETIC stored-forecast records for persistence tests (task 18). Invented values only.

``TEST_TSB_FIRST`` is a test-only policy that no production code uses. It selects
``tsb_empirical`` where the approved ``rule_v1`` would select ``historical_mean``, so storing it
shows persistence records a decision without depending on any production policy.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from memreda.forecasting.domain.policy import AttemptStatus, ChainEntry, Policy
from memreda.forecasting.domain.records import PointRecord, RunRecord, SeriesRecord, WindowRecord

SYNTHETIC = True
ORIGIN = date(2026, 3, 1)
AS_OF = datetime(2026, 3, 2, 5, 0, tzinfo=UTC)
TEST_TSB_FIRST = Policy(
    policy_id="test_tsb_first",
    version="1",
    primary_candidates=("tsb_empirical", "historical_mean"),
    baseline_candidates=("historical_mean", "naive"),
    comparators=(),
)
SELECTED, INELIGIBLE, FAILED = (
    AttemptStatus.SELECTED, AttemptStatus.INELIGIBLE, AttemptStatus.FAILED
)  # fmt: skip
SKIPPED, NOT_APPLICABLE, NOT_TRIED = (
    AttemptStatus.SKIPPED, AttemptStatus.NOT_APPLICABLE, AttemptStatus.NOT_TRIED
)  # fmt: skip
NOT_EVALUATED = AttemptStatus.NOT_EVALUATED
QS = tuple(Decimal(v) for v in (0, 0, 0, 1, 2, 3, 5, 6, 9))
HASH = "ab" * 32


def chain(*entries: tuple[str, AttemptStatus, tuple[str, ...]]) -> tuple[ChainEntry, ...]:
    return tuple(ChainEntry(m, "1", status, reasons) for m, status, reasons in entries)


def points(horizon: int, quantiles: tuple[Decimal, ...] = QS) -> tuple[PointRecord, ...]:
    spec = {"family": "zero_inflated_empirical", "occurrence": "1/4", "sizes": {}}
    return tuple(
        PointRecord(ORIGIN + timedelta(days=h), h, quantiles, Decimal("2.5"), spec)
        for h in range(1, horizon + 1)
    )


def windows(horizon: int) -> tuple[WindowRecord, ...]:
    return tuple(
        WindowRecord(
            k,
            tuple(q * k for q in QS),
            Decimal("2.5") * k,
            "mc_cumulative_samples",
            10_000,
            "All days share p and pi, drawn once per path.",
            (),
        )
        for k in range(1, horizon + 1)
    )


def series(
    product: UUID,
    *,
    role: str = "primary",
    produced: bool = True,
    model: str = "tsb_empirical",
    fallback: tuple[ChainEntry, ...] | None = None,
    horizon: int = 7,
    with_windows: bool = True,
    **overrides: Any,
) -> SeriesRecord:
    if fallback is None:
        candidates = (
            TEST_TSB_FIRST.primary_candidates
            if role == "primary"
            else (TEST_TSB_FIRST.baseline_candidates)
        )
        if produced:
            rest = tuple((m, NOT_TRIED, ("eligible",)) for m in candidates if m != model)
            fallback = chain((model, SELECTED, ()), *rest)
        else:
            fallback = chain(*((m, INELIGIBLE, ("too_few_positive_days",)) for m in candidates))
    values: dict[str, Any] = {
        "id": uuid4(),
        "product_id": product,
        "role": role,
        "outcome": "produced" if produced else "not_produced",
        "reason_code": None if produced else "model_ineligible",
        "reason_detail": {} if produced else {"tsb_empirical": ["too_few_positive_days"]},
        "contributing_conditions": (),
        "exposure": {"start": "2025-01-01", "basis": "all_history", "policy": "mask"},
        "degraded": False,
        "requested_model": fallback[0].model_id,
        "model_id": model if produced else None,
        "model_version": "1" if produced else None,
        "model_params": {"alpha": "1/20"} if produced else None,
        "fallback_chain": fallback,
        "base_unit": "each",
        "is_discrete": True,
        "series_class": "intermittent",
        "data_summary": {"n_usable": 182},
        "quality_flags": ("params_default_unvalidated",),
        "input_sha256": HASH,
        "input_batch_ids": (uuid4(),),
        "series_seed": 12345,
        "output_sha256": HASH if produced else None,
        "windows_unavailable_reason": None
        if produced and with_windows
        else ("no_joint_distribution" if produced else None),
        "points": points(horizon) if produced else (),
        "windows": windows(horizon) if produced and with_windows else (),
    }
    return SeriesRecord(**(values | overrides))


def run(
    store: UUID,
    series_rows: tuple[SeriesRecord, ...],
    *,
    policy: Policy = TEST_TSB_FIRST,
    horizon: int = 7,
    **overrides: Any,
) -> RunRecord:
    primaries = [s for s in series_rows if s.role == "primary"]
    produced = sum(1 for s in primaries if s.outcome == "produced")
    values: dict[str, Any] = {
        "id": uuid4(),
        "store_id": store,
        "client_request_id": uuid4(),
        "origin_date": ORIGIN,
        "horizon_days": horizon,
        "as_of": AS_OF,
        "generated_at": AS_OF + timedelta(minutes=1),
        "requested_by": "analyst@synthetic.test",
        "actor_kind": "human",
        "policy_id": policy.policy_id,
        "policy_version": policy.version,
        "config": {"policy": policy.canonical(), "model": {"windows": True}},
        "config_sha256": HASH,
        "seed": 7,
        "code_version": "unknown",
        "lock_sha256": "unknown",
        "platform": {"python": "3.12", "numpy": "2.5.5", "scipy": "1.18.1"},
        "run_flags": ("code_version_unknown", "lock_hash_unknown"),
        "status": "completed" if produced == len(primaries) else "completed_with_failures",
        "series_requested": len(primaries),
        "series_produced": produced,
        "data_origin": "live",
        "request_sha256": "cd" * 32,
        "content_sha256": "ef" * 32,
        "run_sha256": HASH,
        "series": series_rows,
    }
    return RunRecord(**(values | overrides))
