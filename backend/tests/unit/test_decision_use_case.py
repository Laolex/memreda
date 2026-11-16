"""The decision use case against an in-memory unit of work (no database).

``InMemoryUnitOfWork`` snapshots state on BEGIN and restores it on any
exception, which mirrors a database rollback, so atomicity rules are visible
in fast tests. The same scenarios run against PostgreSQL in
tests/integration/test_approval_transaction.py.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from memreda.application.decisions import (
    DecideOnRecommendation,
    DecideOnRecommendationHandler,
    IdempotencyKeyReused,
    RecommendationNotFound,
)
from memreda.application.unit_of_work import DecisionPorts
from memreda.core.clock import FixedClock
from memreda.core.errors import DomainError, PermissionDenied, TransactionConflict
from memreda.core.identity import ActorKind, Role
from memreda.ledger.api import LedgerEntry, first_invalid_sequence
from memreda.ledger.domain.chain import next_entry
from memreda.recommendation.api import (
    DecisionAction,
    DecisionRecord,
    NewRecommendation,
    RecommendationExpired,
    RecommendationNotPending,
    RecommendationSnapshot,
    RecommendationState,
    StaleRecommendationVersion,
)
from tests.factories import T0, actor, content_hash


@dataclass
class _State:
    recommendations: dict[UUID, RecommendationSnapshot] = field(default_factory=dict)
    decisions: list[DecisionRecord] = field(default_factory=list)
    ledger: list[LedgerEntry] = field(default_factory=list)


class _Recommendations:
    def __init__(self, state: _State, tenant_id: UUID) -> None:
        self.s, self.tenant_id = state, tenant_id

    def add_proposed(self, rec: NewRecommendation) -> None:
        self.s.recommendations[rec.id] = RecommendationSnapshot(
            rec.id,
            self.tenant_id,
            RecommendationState.PROPOSED,
            1,
            rec.content_sha256,
            rec.expires_at,
        )

    def get(self, rid: UUID) -> RecommendationSnapshot | None:
        rec = self.s.recommendations.get(rid)
        return rec if rec is not None and rec.tenant_id == self.tenant_id else None

    get_for_update = get

    def find_decision_by_idempotency_key(self, key: UUID) -> DecisionRecord | None:
        return next(
            (
                d
                for d in self.s.decisions
                if d.idempotency_key == key and d.tenant_id == self.tenant_id
            ),
            None,
        )

    def record_decision(self, d: DecisionRecord) -> None:
        self.s.decisions.append(d)
        rec = self.s.recommendations[d.recommendation_id]
        if rec.version != d.recommendation_version:
            raise TransactionConflict("recommendation_version_changed")
        self.s.recommendations[rec.id] = replace(
            rec, state=d.resulting_state, version=rec.version + 1
        )


class _Ledger:
    def __init__(self, state: _State, tenant_id: UUID, fail: bool) -> None:
        self.s, self.tenant_id, self.fail = state, tenant_id, fail

    def append(
        self,
        *,
        payload_type: str,
        subject_id: UUID,
        payload: Mapping[str, Any],
        recorded_at: datetime,
    ) -> LedgerEntry:
        if self.fail:
            raise RuntimeError("simulated ledger failure")
        mine = [e for e in self.s.ledger if e.tenant_id == self.tenant_id]
        new = next_entry(
            previous=mine[-1] if mine else None,
            tenant_id=self.tenant_id,
            payload_type=payload_type,
            subject_id=subject_id,
            payload=payload,
            recorded_at=recorded_at,
        )
        self.s.ledger.append(new)
        return new

    def find_by_subject(self, payload_type: str, subject_id: UUID) -> LedgerEntry | None:
        return next((e for e in self.s.ledger if e.subject_id == subject_id), None)

    def entries(self) -> list[LedgerEntry]:
        return [e for e in self.s.ledger if e.tenant_id == self.tenant_id]


class InMemoryUnitOfWork:
    def __init__(self) -> None:
        self.state = _State()
        self.began = 0
        self.committed = 0
        self.rolled_back = 0
        self.fail_ledger = False

    @contextmanager
    def transaction(self, tenant_id: UUID) -> Iterator[DecisionPorts]:
        self.began += 1
        before = copy.deepcopy(self.state)
        try:
            yield DecisionPorts(
                _Recommendations(self.state, tenant_id),
                _Ledger(self.state, tenant_id, self.fail_ledger),
            )
        except BaseException:
            self.state = before
            self.rolled_back += 1
            raise
        self.committed += 1


@pytest.fixture
def uow() -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork()


TENANT = uuid4()
APPROVER = actor(tenant_id=TENANT)


def _seed(uow: InMemoryUnitOfWork, *, expires_in: timedelta | None = timedelta(days=1)) -> UUID:
    rid = uuid4()
    with uow.transaction(TENANT) as tx:
        tx.recommendations.add_proposed(
            NewRecommendation(
                rid, content_hash(str(rid)), T0, T0 + expires_in if expires_in is not None else None
            )
        )
    return rid


def _cmd(rid: UUID, **overrides: Any) -> DecideOnRecommendation:
    base: dict[str, Any] = {
        "recommendation_id": rid,
        "action": DecisionAction.APPROVE,
        "expected_version": 1,
        "idempotency_key": uuid4(),
    }
    base.update(overrides)
    return DecideOnRecommendation(**base)


def _handler(uow: InMemoryUnitOfWork) -> DecideOnRecommendationHandler:
    return DecideOnRecommendationHandler(uow, FixedClock(T0))


def test_approval_writes_decision_and_ledger_entry_together(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    outcome = _handler(uow)(APPROVER, _cmd(rid))
    assert outcome.replayed is False
    assert outcome.decision.resulting_state is RecommendationState.APPROVED
    assert uow.state.recommendations[rid].state is RecommendationState.APPROVED
    assert uow.state.recommendations[rid].version == 2
    assert [d.id for d in uow.state.decisions] == [outcome.decision.id]
    assert [e.subject_id for e in uow.state.ledger] == [outcome.decision.id]
    assert first_invalid_sequence(uow.state.ledger) is None


@pytest.mark.invariant("I-L1")
@pytest.mark.parametrize(
    ("kind", "roles", "code"),
    [
        (ActorKind.SERVICE, (Role.ADMIN, Role.ANALYST), "human_approval_required"),
        (ActorKind.HUMAN, (Role.VIEWER, Role.ANALYST, Role.ADMIN), "approver_role_required"),
    ],
)
def test_only_human_approvers_reach_the_transaction(
    uow: InMemoryUnitOfWork, kind: ActorKind, roles: tuple[Role, ...], code: str
) -> None:
    rid = _seed(uow)
    began = uow.began
    with pytest.raises(PermissionDenied) as info:
        _handler(uow)(actor(tenant_id=TENANT, kind=kind, roles=roles), _cmd(rid))
    assert info.value.code == code
    assert uow.began == began  # no transaction was even opened
    assert uow.state.decisions == []


@pytest.mark.invariant("I-L6")
def test_ledger_failure_rolls_back_the_decision(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    uow.fail_ledger = True
    with pytest.raises(RuntimeError, match="simulated ledger failure"):
        _handler(uow)(APPROVER, _cmd(rid))
    assert uow.rolled_back == 1
    assert uow.state.decisions == []
    assert uow.state.ledger == []
    assert uow.state.recommendations[rid].state is RecommendationState.PROPOSED


def test_same_idempotency_key_replays_without_new_writes(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    cmd = _cmd(rid)
    first = _handler(uow)(APPROVER, cmd)
    second = _handler(uow)(APPROVER, cmd)
    assert second.replayed is True
    assert second.decision == first.decision
    assert second.ledger_entry == first.ledger_entry
    assert len(uow.state.decisions) == 1
    assert len(uow.state.ledger) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"action": DecisionAction.REJECT},
        {"reason": "different"},
        {"expected_version": 2},
    ],
)
def test_reusing_a_key_for_a_different_request_fails(
    uow: InMemoryUnitOfWork, change: dict[str, Any]
) -> None:
    rid = _seed(uow)
    cmd = _cmd(rid)
    _handler(uow)(APPROVER, cmd)
    with pytest.raises(IdempotencyKeyReused):
        _handler(uow)(APPROVER, replace(cmd, **change))
    assert len(uow.state.decisions) == 1


def test_key_reused_by_another_user_is_not_replayed(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    cmd = _cmd(rid)
    _handler(uow)(APPROVER, cmd)
    other = actor(tenant_id=TENANT, subject="someone-else@synthetic.test")
    with pytest.raises(IdempotencyKeyReused):
        _handler(uow)(other, cmd)


def test_second_decision_with_new_key_is_refused(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    _handler(uow)(APPROVER, _cmd(rid))
    with pytest.raises(RecommendationNotPending):
        _handler(uow)(APPROVER, _cmd(rid, expected_version=2))
    assert len(uow.state.ledger) == 1


def test_stale_version_and_expiry_write_nothing(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    with pytest.raises(StaleRecommendationVersion):
        _handler(uow)(APPROVER, _cmd(rid, expected_version=7))
    expired = _seed(uow, expires_in=timedelta(0))
    with pytest.raises(RecommendationExpired):
        _handler(uow)(APPROVER, _cmd(expired))
    assert uow.state.decisions == []
    assert uow.state.ledger == []


def test_unknown_or_other_tenant_recommendation_is_not_found(uow: InMemoryUnitOfWork) -> None:
    rid = _seed(uow)
    with pytest.raises(RecommendationNotFound):
        _handler(uow)(APPROVER, _cmd(uuid4()))
    with pytest.raises(RecommendationNotFound):
        _handler(uow)(actor(tenant_id=uuid4()), _cmd(rid))


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"expected_version": 0}, "invalid_expected_version"),
        ({"reason": "x" * 2001}, "reason_too_long"),
    ],
)
def test_invalid_commands_are_rejected_before_the_transaction(
    uow: InMemoryUnitOfWork, change: dict[str, Any], code: str
) -> None:
    rid = _seed(uow)
    began = uow.began
    with pytest.raises(DomainError) as info:
        _handler(uow)(APPROVER, _cmd(rid, **change))
    assert info.value.code == code
    assert uow.began == began
