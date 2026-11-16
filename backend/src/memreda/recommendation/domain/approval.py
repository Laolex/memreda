"""Pure rules for deciding on a recommendation. No I/O, no framework imports."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from memreda.core.errors import DomainError


class RecommendationState(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    MODIFIED_AND_APPROVED = "modified_and_approved"
    EXPIRED = "expired"


class DecisionAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    # "modify_and_approve" needs order quantities; added with the recommendation spec.


RESULTING_STATE: dict[DecisionAction, RecommendationState] = {
    DecisionAction.APPROVE: RecommendationState.APPROVED,
    DecisionAction.REJECT: RecommendationState.REJECTED,
}


class RecommendationNotPending(DomainError):
    def __init__(self, state: RecommendationState) -> None:
        super().__init__(
            "recommendation_not_pending",
            409,
            "Recommendation is not awaiting a decision",
            current_state=state.value,
        )


class RecommendationExpired(DomainError):
    def __init__(self) -> None:
        super().__init__("recommendation_expired", 409, "Recommendation has expired")


class StaleRecommendationVersion(DomainError):
    def __init__(self, expected: int, current: int) -> None:
        super().__init__(
            "stale_recommendation_version",
            409,
            "Recommendation changed since it was reviewed",
            expected_version=expected,
            current_version=current,
        )


def decide(
    *,
    state: RecommendationState,
    version: int,
    expires_at: datetime | None,
    action: DecisionAction,
    expected_version: int,
    now: datetime,
) -> RecommendationState:
    """Return the state the recommendation moves to, or raise why it cannot.

    Checks run in this order so the most useful reason is reported:
    not pending, then expired, then version mismatch.
    """
    if state is not RecommendationState.PROPOSED:
        raise RecommendationNotPending(state)
    if expires_at is not None and now >= expires_at:
        raise RecommendationExpired()
    if version != expected_version:
        raise StaleRecommendationVersion(expected_version, version)
    return RESULTING_STATE[action]
