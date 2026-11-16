"""SQL adapter for ``RecommendationRepository``.

Every query filters by ``tenant_id`` explicitly; Row-Level Security enforces
the same rule in PostgreSQL as defence in depth.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Row, Select, insert, select, update

from memreda.core.errors import TransactionConflict
from memreda.core.identity import ActorKind
from memreda.recommendation.api import (
    DecisionAction,
    DecisionRecord,
    NewRecommendation,
    RecommendationSnapshot,
    RecommendationState,
)
from memreda.recommendation.persistence.tables import decision, recommendation


def _snapshot(row: Row[tuple[object, ...]]) -> RecommendationSnapshot:
    m = row._mapping
    return RecommendationSnapshot(
        id=m["id"],
        tenant_id=m["tenant_id"],
        state=RecommendationState(m["state"]),
        version=m["version"],
        content_sha256=m["content_sha256"],
        expires_at=m["expires_at"],
    )


class SqlRecommendationRepository:
    def __init__(self, conn: Connection, tenant_id: UUID) -> None:
        self._conn = conn
        self._tenant_id = tenant_id

    def add_proposed(self, rec: NewRecommendation) -> None:
        self._conn.execute(
            insert(recommendation).values(
                id=rec.id,
                tenant_id=self._tenant_id,
                state=RecommendationState.PROPOSED.value,
                version=1,
                content_sha256=rec.content_sha256,
                created_at=rec.created_at,
                expires_at=rec.expires_at,
                updated_at=rec.created_at,
            )
        )

    def _select(self, recommendation_id: UUID) -> Select[Any]:
        return select(recommendation).where(
            recommendation.c.tenant_id == self._tenant_id,
            recommendation.c.id == recommendation_id,
        )

    def get(self, recommendation_id: UUID) -> RecommendationSnapshot | None:
        row = self._conn.execute(self._select(recommendation_id)).first()
        return _snapshot(row) if row is not None else None

    def get_for_update(self, recommendation_id: UUID) -> RecommendationSnapshot | None:
        row = self._conn.execute(self._select(recommendation_id).with_for_update()).first()
        return _snapshot(row) if row is not None else None

    def find_decision_by_idempotency_key(self, key: UUID) -> DecisionRecord | None:
        row = self._conn.execute(
            select(decision).where(
                decision.c.tenant_id == self._tenant_id, decision.c.idempotency_key == key
            )
        ).first()
        if row is None:
            return None
        m = row._mapping
        return DecisionRecord(
            id=m["id"],
            tenant_id=m["tenant_id"],
            recommendation_id=m["recommendation_id"],
            recommendation_version=m["recommendation_version"],
            action=DecisionAction(m["action"]),
            resulting_state=RecommendationState(m["resulting_state"]),
            actor_subject=m["actor_subject"],
            actor_kind=ActorKind(m["actor_kind"]),
            reason=m["reason"],
            idempotency_key=m["idempotency_key"],
            request_sha256=m["request_sha256"],
            decided_at=m["decided_at"],
        )

    def record_decision(self, d: DecisionRecord) -> None:
        if d.tenant_id != self._tenant_id:
            raise ValueError("decision tenant does not match the unit of work tenant")
        self._conn.execute(
            insert(decision).values(
                id=d.id,
                tenant_id=d.tenant_id,
                recommendation_id=d.recommendation_id,
                recommendation_version=d.recommendation_version,
                action=d.action.value,
                resulting_state=d.resulting_state.value,
                actor_subject=d.actor_subject,
                actor_kind=d.actor_kind.value,
                reason=d.reason,
                idempotency_key=d.idempotency_key,
                request_sha256=d.request_sha256,
                decided_at=d.decided_at,
            )
        )
        result = self._conn.execute(
            update(recommendation)
            .where(
                recommendation.c.tenant_id == self._tenant_id,
                recommendation.c.id == d.recommendation_id,
                recommendation.c.version == d.recommendation_version,
                recommendation.c.state == RecommendationState.PROPOSED.value,
            )
            .values(
                state=d.resulting_state.value,
                version=recommendation.c.version + 1,
                updated_at=d.decided_at,
            )
        )
        if result.rowcount != 1:
            raise TransactionConflict("recommendation_version_changed")
