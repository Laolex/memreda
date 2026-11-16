"""Public interface of the recommendation module.

Framework-free: DTOs, decision rules, and the repository protocol that the
application layer uses inside a unit of work. The SQL implementation lives in
``persistence`` and is wired in by the composition root (``memreda.app``).

Recommendation generation is not implemented yet. ``add_proposed`` exists so
the approval boundary can be exercised and tested.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from memreda.core.identity import ActorKind
from memreda.recommendation.domain.approval import (
    DecisionAction,
    RecommendationExpired,
    RecommendationNotPending,
    RecommendationState,
    StaleRecommendationVersion,
    decide,
)

__all__ = [
    "DecisionAction",
    "DecisionRecord",
    "NewRecommendation",
    "RecommendationExpired",
    "RecommendationNotPending",
    "RecommendationRepository",
    "RecommendationSnapshot",
    "RecommendationState",
    "StaleRecommendationVersion",
    "decide",
]


@dataclass(frozen=True, slots=True)
class NewRecommendation:
    id: UUID
    content_sha256: str  # hash of the (future) plan + explanation document
    created_at: datetime
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RecommendationSnapshot:
    id: UUID
    tenant_id: UUID
    state: RecommendationState
    version: int
    content_sha256: str
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """A human decision. Insert-only once written."""

    id: UUID
    tenant_id: UUID
    recommendation_id: UUID
    recommendation_version: int
    action: DecisionAction
    resulting_state: RecommendationState
    actor_subject: str
    actor_kind: ActorKind
    reason: str | None
    idempotency_key: UUID
    request_sha256: str
    decided_at: datetime


class RecommendationRepository(Protocol):
    """Bound to one tenant and one open transaction."""

    def add_proposed(self, recommendation: NewRecommendation) -> None: ...

    def get(self, recommendation_id: UUID) -> RecommendationSnapshot | None: ...

    def get_for_update(self, recommendation_id: UUID) -> RecommendationSnapshot | None:
        """Load and row-lock until the transaction ends (serializes deciders)."""
        ...

    def find_decision_by_idempotency_key(self, key: UUID) -> DecisionRecord | None: ...

    def record_decision(self, decision: DecisionRecord) -> None:
        """Insert the decision and move the recommendation to its resulting state.

        Raises ``TransactionConflict`` if the recommendation's version is no
        longer ``decision.recommendation_version``.
        """
        ...
