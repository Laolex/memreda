"""Stored forecast records (design 7.1; task 18). Pure data, no I/O.

A record describes a forecasting **decision**, not only its output: which policy (id, version
and canonical definition in ``config``), every candidate the policy named with what happened to
it (``fallback_chain``), why a series was not produced, and why windows are absent. Nothing here
names a particular policy (task 17 requirement), so any policy can be stored and read back.

The database enforces the same rules again (migration 0006); these checks exist so a bad record
fails in Python with a clear message before any SQL runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from memreda.forecasting.domain.policy import AttemptStatus, ChainEntry, validate_chain

GATE_REASONS = frozenset(
    {"unsupported_input", "cold_start", "stale_history", "censored_history",
     "insufficient_history", "no_demand_observed"}
)  # fmt: skip
WINDOWS_UNAVAILABLE = frozenset(
    {"no_joint_distribution", "deferred_performance", "disabled_by_config"}
)


class InvalidRecord(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PointRecord:
    target_date: date
    horizon_step: int
    quantiles: tuple[Decimal, ...]  # the nine q9-v1 levels
    mean_base_qty: Decimal
    distribution_spec: dict[str, Any]


@dataclass(frozen=True, slots=True)
class WindowRecord:
    days: int
    quantiles: tuple[Decimal, ...]
    mean_base_qty: Decimal
    method: str
    mc_paths: int
    dependence: str
    unsupported_levels: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SeriesRecord:
    id: UUID  # the forecast id
    product_id: UUID
    role: str  # "primary" | "baseline"
    outcome: str  # "produced" | "not_produced"
    reason_code: str | None
    reason_detail: dict[str, Any]
    contributing_conditions: tuple[str, ...]
    exposure: dict[str, Any] | None  # None only when gate G0 could not build the series
    degraded: bool
    requested_model: str
    model_id: str | None
    model_version: str | None
    model_params: dict[str, Any] | None
    fallback_chain: tuple[ChainEntry, ...]
    base_unit: str
    is_discrete: bool
    series_class: str | None  # None only at gate G0
    data_summary: dict[str, Any] | None  # None only at gate G0
    quality_flags: tuple[str, ...]
    input_sha256: str | None  # None only at gate G0
    input_batch_ids: tuple[UUID, ...]
    series_seed: int
    output_sha256: str | None
    windows_unavailable_reason: str | None
    points: tuple[PointRecord, ...] = ()
    windows: tuple[WindowRecord, ...] = ()

    def __post_init__(self) -> None:
        produced = self.outcome == "produced"
        if self.role not in {"primary", "baseline"} or self.outcome not in {
            "produced",
            "not_produced",
        }:
            raise InvalidRecord("role or outcome is not a known value")
        if (self.reason_code is None) != produced:
            raise InvalidRecord("a reason code exactly when the series was not produced")
        if produced != (self.model_id is not None) or produced != bool(self.points):
            raise InvalidRecord("a produced series has a model and points; others have neither")
        if self.windows_unavailable_reason not in WINDOWS_UNAVAILABLE | {None}:
            raise InvalidRecord("unknown windows_unavailable_reason")
        unbuilt = [
            x is None for x in (self.input_sha256, self.data_summary, self.exposure,
                                self.series_class)
        ]  # fmt: skip
        if any(unbuilt) and (not all(unbuilt) or self.reason_code != "unsupported_input"):
            raise InvalidRecord("only a series refused at gate G0 lacks input, summary and class")
        gated = any(e.status is AttemptStatus.NOT_EVALUATED for e in self.fallback_chain)
        if gated != (self.reason_code in GATE_REASONS):
            raise InvalidRecord("not_evaluated exactly when a data gate refused the series")
        has_windows = produced and self.windows_unavailable_reason is None
        if has_windows != bool(self.windows):
            raise InvalidRecord("windows are stored exactly when no unavailable reason is given")
        try:
            validate_chain(
                self.fallback_chain,
                produced=produced,
                model_id=self.model_id,
                requested_model=self.requested_model,
            )
        except ValueError as exc:
            raise InvalidRecord(f"fallback chain: {exc}") from exc


@dataclass(frozen=True, slots=True)
class RunHeader:
    """A stored run without its series: what lists and single-series reads return."""

    id: UUID
    store_id: UUID
    client_request_id: UUID
    origin_date: date
    horizon_days: int
    as_of: datetime
    generated_at: datetime
    requested_by: str
    actor_kind: str
    policy_id: str
    policy_version: str
    config: dict[str, Any]
    config_sha256: str
    seed: int
    code_version: str
    lock_sha256: str
    platform: dict[str, str]
    run_flags: tuple[str, ...]
    status: str
    series_requested: int
    series_produced: int
    data_origin: str
    request_sha256: str
    content_sha256: str
    run_sha256: str


@dataclass(frozen=True, slots=True)
class RunRecord:
    id: UUID
    store_id: UUID
    client_request_id: UUID
    origin_date: date
    horizon_days: int
    as_of: datetime
    generated_at: datetime
    requested_by: str
    actor_kind: str
    policy_id: str
    policy_version: str
    config: dict[str, Any]  # includes "policy": the policy's canonical definition
    config_sha256: str
    seed: int
    code_version: str
    lock_sha256: str
    platform: dict[str, str]
    run_flags: tuple[str, ...]
    status: str
    series_requested: int
    series_produced: int
    data_origin: str
    request_sha256: str  # fcast-request-v1: what the client asked (design 7.2a)
    content_sha256: str  # fcast-content-v1: preview equivalence (I-F22)
    run_sha256: str  # fcast-run-v1: integrity of everything stored (design 7.2a)
    series: tuple[SeriesRecord, ...]

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Every rule of a stored run that Python can check. The repository calls it again
        before writing, because a record can be built around ``__post_init__``."""
        policy = self.config.get("policy") if isinstance(self.config, dict) else None
        if not isinstance(policy, dict) or (policy.get("policy_id"), policy.get("version")) != (
            self.policy_id,
            self.policy_version,
        ):
            raise InvalidRecord("config.policy must be the canonical definition of this policy")
        lists = {role: policy.get(f"{role}_candidates") for role in ("primary", "baseline")}
        if (
            not all(
                isinstance(v, list) and all(isinstance(m, str) for m in v) for v in lists.values()
            )
            or not lists["primary"]
        ):
            raise InvalidRecord("config.policy must list its primary and baseline candidates")
        for s in self.series:
            try:
                validate_chain(
                    s.fallback_chain,
                    produced=s.outcome == "produced",
                    model_id=s.model_id,
                    requested_model=s.requested_model,
                    candidates=lists[s.role],
                )
            except ValueError as exc:
                raise InvalidRecord(f"{s.role} chain of {s.product_id}: {exc}") from exc
        primaries = [s for s in self.series if s.role == "primary"]
        produced = {s.product_id for s in primaries if s.outcome == "produced"}
        baselines = [s for s in self.series if s.role == "baseline"]
        if len(primaries) != self.series_requested or len(produced) != self.series_produced:
            raise InvalidRecord("series counts do not match the primary series (I-F18)")
        if len({s.product_id for s in primaries}) != len(primaries):
            raise InvalidRecord("one primary series per product")
        if sorted(s.product_id for s in baselines) != sorted(produced):
            raise InvalidRecord("one baseline row per produced primary, and no other")
        expected = (
            "completed"
            if self.series_produced == self.series_requested
            else ("completed_with_failures")
        )
        if self.status != expected:
            raise InvalidRecord(f"status must be {expected}")
        for s in self.series:
            if s.outcome == "produced" and len(s.points) != self.horizon_days:
                raise InvalidRecord("a produced series has one point per horizon day")
            if s.windows and [w.days for w in s.windows] != list(range(1, self.horizon_days + 1)):
                raise InvalidRecord("windows cover every length 1..H")


class RunAlreadyExists(Exception):
    """A run with this client_request_id exists for the tenant (idempotency, task 19)."""

    def __init__(self, client_request_id: UUID) -> None:
        super().__init__(f"forecast run for request {client_request_id} already exists")
        self.client_request_id = client_request_id
