"""HTTP adapter for backtests (``/api/v1/backtests``). Read-only; nothing is stored.

A backtest scores the forecast policy on past origins. Class A is optimistic about knowledge
time (L-E1). Class B replays what was known at each origin and is refused, never downgraded to
class A, when the history cannot be replayed (I-E11). Results are evidence, not accuracy claims.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from memreda.application.backtests import (
    DEFAULT_MIN_KNOWN_FRACTION,
    BacktestRequest,
    BacktestService,
)
from memreda.application.common import Invalid
from memreda.core.auth import CurrentActor
from memreda.evaluation.api import EvidenceClass
from memreda.forecasting.api import PreExposurePolicy

router = APIRouter(prefix="/api/v1", tags=["backtests"])

_CLASSES = {
    "A": EvidenceClass.A_STATISTICAL_ROLLING_ORIGIN,
    "B": EvidenceClass.B_KNOWLEDGE_TIME_REPLAY,
}


class BacktestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_id: UUID
    product_ids: list[UUID]
    evidence_class: Literal["A", "B"] = "A"
    horizon_days: int = 14
    n_origins: int = 8
    spacing_days: int = 7
    last_origin: date | None = None
    as_of: datetime | None = None
    seed: int = 0
    pre_exposure_policy: Literal["mask", "keep"] | None = None
    origin_lag_hours: int = 6
    maturity_days: int = 7
    min_known_fraction: Decimal = Field(
        default=Decimal(DEFAULT_MIN_KNOWN_FRACTION.numerator)
        / Decimal(DEFAULT_MIN_KNOWN_FRACTION.denominator)
    )

    def to_request(self) -> BacktestRequest:
        policy = (
            None
            if self.pre_exposure_policy is None
            else PreExposurePolicy(self.pre_exposure_policy)
        )
        return BacktestRequest(
            store_id=self.store_id,
            product_ids=tuple(self.product_ids),
            evidence_class=_CLASSES[self.evidence_class],
            horizon_days=self.horizon_days,
            n_origins=self.n_origins,
            spacing_days=self.spacing_days,
            last_origin=self.last_origin,
            as_of=self.as_of,
            seed=self.seed,
            pre_exposure_policy=policy,
            origin_lag=timedelta(hours=self.origin_lag_hours),
            maturity=timedelta(days=self.maturity_days),
            min_known_fraction=Fraction(self.min_known_fraction),
        )


class BacktestOut(BaseModel):
    """The report. ``optimistic`` and ``notice`` say what kind of evidence it is."""

    model_config = ConfigDict(extra="allow")

    persisted: Literal[False] = False
    value_kind: Literal["estimated"] = "estimated"
    evidence_class: str
    optimistic: bool
    notice: dict[str, str]
    data_origin: str
    as_of: datetime
    origins: list[date]
    pre_exposure_policy: str
    config_sha256: str
    metrics: dict[str, Any]
    comparisons: dict[str, Any]
    origins_excluded: dict[str, int]
    origin_knowledge: list[dict[str, Any]]


class PolicyComparisonOut(BaseModel):
    persisted: Literal[False] = False
    question: str
    evidence_class: str
    data_origin: str
    keep_vs_mask: dict[str, Any]
    mask: BacktestOut
    keep: BacktestOut


def _service(request: Request) -> BacktestService:
    service: BacktestService = request.app.state.backtests
    return service


@router.post("/backtests", response_model=BacktestOut)
def create_backtest(body: BacktestIn, actor: CurrentActor, request: Request) -> BacktestOut:
    """Backtest the forecast policy for up to 50 products of one store. Nothing is stored."""
    run = _service(request).backtest(actor, body.to_request())
    return BacktestOut.model_validate(run.as_dict())


@router.post("/backtests/exposure-policy-comparison", response_model=PolicyComparisonOut)
def compare_exposure_policies(
    body: BacktestIn, actor: CurrentActor, request: Request
) -> PolicyComparisonOut:
    """Run the same backtest with pre-exposure days masked and kept (decision D-F2).

    Both policies are run, so ``pre_exposure_policy`` must not be set.
    """
    if body.pre_exposure_policy is not None:
        raise Invalid("policy_not_allowed", "the comparison runs both policies; omit it")
    comparison = _service(request).compare_exposure_policies(actor, body.to_request())
    return PolicyComparisonOut.model_validate(comparison.as_dict())
