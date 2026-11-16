"""Use case: a human records a decision on a recommendation (ADR 0001).

The decision and its ledger entry are written in ONE transaction. If either
write fails, neither persists. Steps:

1. Authorization: the actor is an authenticated human with the approver role.
   (Authentication happened at the edge; an ``Actor`` cannot be anonymous.)
2. Load the recommendation and lock its row (concurrent deciders serialize).
3. Idempotency: a repeated request with the same key returns the original
   outcome without new writes; reuse of a key for a different request fails.
4. Eligibility and version: the recommendation is pending, not expired, and
   still at the version the human reviewed.
5. Record the decision (insert-only) and move the recommendation's state.
6. Append the immutable, hash-chained ledger entry.
7. Commit both.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

from memreda.application.unit_of_work import DecisionPorts, UnitOfWork
from memreda.core.clock import Clock
from memreda.core.errors import DomainError, PermissionDenied
from memreda.core.identity import Actor, Role
from memreda.ledger.api import LedgerEntry, canonical_json
from memreda.recommendation.api import DecisionAction, DecisionRecord, decide

DECISION_PAYLOAD_TYPE = "recommendation.decision.v1"
MAX_REASON_LENGTH = 2_000


@dataclass(frozen=True, slots=True)
class DecideOnRecommendation:
    recommendation_id: UUID
    action: DecisionAction
    expected_version: int
    idempotency_key: UUID
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class DecisionOutcome:
    decision: DecisionRecord
    ledger_entry: LedgerEntry
    replayed: bool


class RecommendationNotFound(DomainError):
    def __init__(self) -> None:
        super().__init__("recommendation_not_found", 404, "Recommendation not found")


class IdempotencyKeyReused(DomainError):
    def __init__(self) -> None:
        super().__init__(
            "idempotency_key_reused",
            422,
            "Idempotency key already used for a different request",
        )


class LedgerEntryMissing(DomainError):
    """A decision exists without its ledger entry: the atomicity guarantee failed."""

    def __init__(self) -> None:
        super().__init__("ledger_entry_missing", 500, "Decision has no ledger entry")


def ensure_human_approver(actor: Actor) -> None:
    """Invariant I-L1: only an authenticated human approver may decide."""
    if not actor.is_human:
        raise PermissionDenied(
            "human_approval_required", "Only a human user may decide on a recommendation."
        )
    if Role.APPROVER not in actor.roles:
        raise PermissionDenied("approver_role_required", "The approver role is required to decide.")


def request_fingerprint(actor: Actor, command: DecideOnRecommendation) -> str:
    document = {
        "action": command.action.value,
        "actor_subject": actor.subject,
        "expected_version": command.expected_version,
        "reason": command.reason,
        "recommendation_id": str(command.recommendation_id),
    }
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


def _validate(command: DecideOnRecommendation) -> None:
    if command.expected_version < 1:
        raise DomainError("invalid_expected_version", 422, "expected_version must be >= 1")
    if command.reason is not None and len(command.reason) > MAX_REASON_LENGTH:
        raise DomainError("reason_too_long", 422, "Reason is too long")


class DecideOnRecommendationHandler:
    def __init__(
        self,
        uow: UnitOfWork[DecisionPorts],
        clock: Clock,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._new_id = new_id

    def __call__(self, actor: Actor, command: DecideOnRecommendation) -> DecisionOutcome:
        ensure_human_approver(actor)  # before any database access
        _validate(command)
        fingerprint = request_fingerprint(actor, command)

        with self._uow.transaction(actor.tenant_id) as tx:
            rec = tx.recommendations.get_for_update(command.recommendation_id)
            if rec is None:
                raise RecommendationNotFound()

            existing = tx.recommendations.find_decision_by_idempotency_key(command.idempotency_key)
            if existing is not None:
                if existing.request_sha256 != fingerprint:
                    raise IdempotencyKeyReused()
                entry = tx.ledger.find_by_subject(DECISION_PAYLOAD_TYPE, existing.id)
                if entry is None:
                    raise LedgerEntryMissing()
                return DecisionOutcome(existing, entry, replayed=True)

            now = self._clock.now()
            resulting_state = decide(
                state=rec.state,
                version=rec.version,
                expires_at=rec.expires_at,
                action=command.action,
                expected_version=command.expected_version,
                now=now,
            )
            decision = DecisionRecord(
                id=self._new_id(),
                tenant_id=actor.tenant_id,
                recommendation_id=rec.id,
                recommendation_version=rec.version,
                action=command.action,
                resulting_state=resulting_state,
                actor_subject=actor.subject,
                actor_kind=actor.kind,
                reason=command.reason,
                idempotency_key=command.idempotency_key,
                request_sha256=fingerprint,
                decided_at=now,
            )
            tx.recommendations.record_decision(decision)
            entry = tx.ledger.append(
                payload_type=DECISION_PAYLOAD_TYPE,
                subject_id=decision.id,
                payload={
                    "action": decision.action.value,
                    "actor": {
                        "auth_method": actor.auth_method,
                        "kind": actor.kind.value,
                        "subject": actor.subject,
                    },
                    "decided_at": now.isoformat(timespec="microseconds"),
                    "decision_id": str(decision.id),
                    "idempotency_key": str(decision.idempotency_key),
                    "reason": decision.reason,
                    "recommendation_content_sha256": rec.content_sha256,
                    "recommendation_id": str(rec.id),
                    "recommendation_version": rec.version,
                    "resulting_state": resulting_state.value,
                },
                recorded_at=now,
            )
        return DecisionOutcome(decision, entry, replayed=False)
