"""HTTP adapter for the decision use case.

``POST /api/v1/recommendations/{id}/decisions`` with header ``Idempotency-Key``.
Requires an authenticated actor; there is no anonymous path to a decision.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from memreda.application.decisions import (
    DecideOnRecommendation,
    DecideOnRecommendationHandler,
    DecisionOutcome,
)
from memreda.core.auth import CurrentActor
from memreda.recommendation.api import DecisionAction

router = APIRouter(prefix="/api/v1", tags=["decisions"])


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: DecisionAction
    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=2_000)


class LedgerEntryRef(BaseModel):
    sequence: int
    entry_hash: str
    prev_hash: str


class DecisionResponse(BaseModel):
    decision_id: UUID
    recommendation_id: UUID
    action: DecisionAction
    resulting_state: str
    actor_subject: str
    decided_at: datetime
    replayed: bool
    ledger_entry: LedgerEntryRef
    status: Literal["recorded"] = "recorded"

    @classmethod
    def from_outcome(cls, outcome: DecisionOutcome) -> DecisionResponse:
        d, e = outcome.decision, outcome.ledger_entry
        return cls(
            decision_id=d.id,
            recommendation_id=d.recommendation_id,
            action=d.action,
            resulting_state=d.resulting_state.value,
            actor_subject=d.actor_subject,
            decided_at=d.decided_at,
            replayed=outcome.replayed,
            ledger_entry=LedgerEntryRef(
                sequence=e.sequence, entry_hash=e.entry_hash, prev_hash=e.prev_hash
            ),
        )


@router.post(
    "/recommendations/{recommendation_id}/decisions",
    status_code=201,
    response_model=DecisionResponse,
)
def decide_on_recommendation(
    recommendation_id: UUID,
    body: DecisionRequest,
    actor: CurrentActor,
    request: Request,
    response: Response,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> DecisionResponse:
    handler: DecideOnRecommendationHandler = request.app.state.decide_on_recommendation
    outcome = handler(
        actor,
        DecideOnRecommendation(
            recommendation_id=recommendation_id,
            action=body.action,
            expected_version=body.expected_version,
            idempotency_key=idempotency_key,
            reason=body.reason,
        ),
    )
    if outcome.replayed:
        response.status_code = 200
    return DecisionResponse.from_outcome(outcome)
