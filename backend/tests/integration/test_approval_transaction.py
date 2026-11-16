"""The approval transaction against PostgreSQL (ADR 0001).

Proves that the decision and its ledger entry commit together or not at all,
and that concurrency, idempotency and tenant isolation hold with real locks.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, text

from memreda.app import bind_decision_ports
from memreda.application.decisions import (
    DecideOnRecommendation,
    DecideOnRecommendationHandler,
    DecisionOutcome,
    RecommendationNotFound,
)
from memreda.application.unit_of_work import DecisionPorts
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.errors import DomainError, TransactionConflict, TransactionFailed
from memreda.core.unit_of_work import SqlUnitOfWork
from memreda.ledger.api import LedgerEntry, first_invalid_sequence
from memreda.ledger.persistence.repository import SqlLedgerRepository
from memreda.recommendation.api import (
    DecisionAction,
    RecommendationNotPending,
    RecommendationState,
)
from tests.factories import T0, actor
from tests.integration.conftest import count_rows, seed_recommendation, set_tenant


def _handler(uow: SqlUnitOfWork[DecisionPorts]) -> DecideOnRecommendationHandler:
    return DecideOnRecommendationHandler(uow, FixedClock(T0))


def _cmd(rid: UUID, key: UUID | None = None) -> DecideOnRecommendation:
    return DecideOnRecommendation(rid, DecisionAction.APPROVE, 1, key or uuid4(), "synthetic ok")


def _state(uow: SqlUnitOfWork[DecisionPorts], tenant: UUID, rid: UUID) -> tuple[str, int]:
    with uow.transaction(tenant) as tx:
        rec = tx.recommendations.get(rid)
    assert rec is not None
    return rec.state.value, rec.version


def _ledger(uow: SqlUnitOfWork[DecisionPorts], tenant: UUID) -> list[LedgerEntry]:
    with uow.transaction(tenant) as tx:
        return tx.ledger.entries()


def _assert_nothing_written(
    engine: Engine, uow: SqlUnitOfWork[DecisionPorts], tenant: UUID, rid: UUID
) -> None:
    assert count_rows(engine, tenant, "recommendation.decision") == 0
    assert count_rows(engine, tenant, "ledger.entry") == 0
    assert _state(uow, tenant, rid) == ("proposed", 1)


def _uow_with_ledger(
    db_settings: Settings,
    app_engine: Engine,
    make_ledger: Callable[[Connection, UUID], Any],
) -> SqlUnitOfWork[DecisionPorts]:
    def bind(conn: Connection, tenant: UUID) -> DecisionPorts:
        ports = bind_decision_ports(conn, tenant)
        return DecisionPorts(ports.recommendations, make_ledger(conn, tenant))

    return SqlUnitOfWork(
        app_engine,
        bind,
        lock_timeout_ms=db_settings.db_lock_timeout_ms,
        statement_timeout_ms=db_settings.db_statement_timeout_ms,
    )


# ---------------------------------------------------------------- happy path


@pytest.mark.invariant("I-L4")
def test_approval_commits_decision_and_ledger_entry(
    decision_uow: SqlUnitOfWork[DecisionPorts], app_engine: Engine, tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    outcome = _handler(decision_uow)(actor(tenant_id=tenant_id), _cmd(rid))

    assert _state(decision_uow, tenant_id, rid) == ("approved", 2)
    assert count_rows(app_engine, tenant_id, "recommendation.decision") == 1
    entries = _ledger(decision_uow, tenant_id)
    assert [e.sequence for e in entries] == [1]
    assert entries[0] == outcome.ledger_entry
    assert first_invalid_sequence(entries) is None
    payload = json.loads(entries[0].payload)
    assert payload["decision_id"] == str(outcome.decision.id)
    assert payload["actor"] == {
        "auth_method": "test",
        "kind": "human",
        "subject": "approver@synthetic.test",
    }
    assert payload["recommendation_version"] == 1


# ---------------------------------------------------------------- rollback


class _LedgerFailingAfterDecisionWrite:
    """Proves the decision row exists in this transaction, then fails the append."""

    def __init__(self, conn: Connection, tenant: UUID) -> None:
        self._conn = conn
        self.decisions_seen_in_transaction = -1

    def append(self, **_: Any) -> LedgerEntry:
        self.decisions_seen_in_transaction = int(
            self._conn.execute(text("SELECT count(*) FROM recommendation.decision")).scalar_one()
        )
        state = self._conn.execute(
            text("SELECT state FROM recommendation.recommendation")
        ).scalar_one()
        assert (self.decisions_seen_in_transaction, state) == (1, "approved")
        raise RuntimeError("simulated ledger append failure")

    def find_by_subject(self, payload_type: str, subject_id: UUID) -> LedgerEntry | None:
        return None

    def entries(self) -> list[LedgerEntry]:
        return []


@pytest.mark.invariant("I-L6")
def test_ledger_failure_after_decision_write_rolls_back_both(
    db_settings: Settings,
    app_engine: Engine,
    decision_uow: SqlUnitOfWork[DecisionPorts],
    tenant_id: UUID,
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    ledgers: list[_LedgerFailingAfterDecisionWrite] = []

    def make(conn: Connection, tenant: UUID) -> _LedgerFailingAfterDecisionWrite:
        ledgers.append(_LedgerFailingAfterDecisionWrite(conn, tenant))
        return ledgers[-1]

    failing = _uow_with_ledger(db_settings, app_engine, make)
    with pytest.raises(RuntimeError, match="simulated ledger append failure"):
        _handler(failing)(actor(tenant_id=tenant_id), _cmd(rid))

    assert ledgers[0].decisions_seen_in_transaction == 1  # the decision was written...
    _assert_nothing_written(app_engine, decision_uow, tenant_id, rid)  # ...and rolled back


class _LedgerViolatingConstraint(SqlLedgerRepository):
    """A real PostgreSQL error inside the ledger insert (CHECK ck_entry_genesis)."""

    def append(
        self,
        *,
        payload_type: str,
        subject_id: UUID,
        payload: Mapping[str, Any],
        recorded_at: datetime,
    ) -> LedgerEntry:
        self._conn.execute(
            text(
                "INSERT INTO ledger.entry (tenant_id, sequence, prev_hash, entry_hash,"
                " payload_type, subject_id, payload, recorded_at)"
                " VALUES (:t, 1, repeat('a', 64), repeat('b', 64), :pt, :s, '{}', :at)"
            ),
            {"t": self._tenant_id, "pt": payload_type, "s": subject_id, "at": recorded_at},
        )
        raise AssertionError("unreachable: the insert must fail")


@pytest.mark.invariant("I-L6")
def test_database_error_in_ledger_insert_rolls_back_both(
    db_settings: Settings,
    app_engine: Engine,
    decision_uow: SqlUnitOfWork[DecisionPorts],
    tenant_id: UUID,
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    failing = _uow_with_ledger(db_settings, app_engine, _LedgerViolatingConstraint)
    with pytest.raises(TransactionFailed) as info:
        _handler(failing)(actor(tenant_id=tenant_id), _cmd(rid))
    assert (info.value.code, info.value.status) == ("transaction_failed", 500)
    _assert_nothing_written(app_engine, decision_uow, tenant_id, rid)


def test_domain_error_after_lock_rolls_back_and_propagates(
    decision_uow: SqlUnitOfWork[DecisionPorts], app_engine: Engine, tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    with pytest.raises(DomainError) as info:
        _handler(decision_uow)(
            actor(tenant_id=tenant_id),
            DecideOnRecommendation(rid, DecisionAction.APPROVE, 5, uuid4()),
        )
    assert info.value.code == "stale_recommendation_version"
    _assert_nothing_written(app_engine, decision_uow, tenant_id, rid)


# ---------------------------------------------------------------- idempotency


def test_retry_with_same_key_replays_without_new_writes(
    decision_uow: SqlUnitOfWork[DecisionPorts], app_engine: Engine, tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    cmd = _cmd(rid)
    first = _handler(decision_uow)(actor(tenant_id=tenant_id), cmd)
    again = _handler(decision_uow)(actor(tenant_id=tenant_id), cmd)
    assert again.replayed is True
    assert again.decision == first.decision
    assert again.ledger_entry == first.ledger_entry
    assert count_rows(app_engine, tenant_id, "recommendation.decision") == 1
    assert count_rows(app_engine, tenant_id, "ledger.entry") == 1


# ---------------------------------------------------------------- concurrency


def _race(n: int, task: Callable[[int], DecisionOutcome]) -> list[DecisionOutcome | Exception]:
    barrier = threading.Barrier(n)

    def run(i: int) -> DecisionOutcome | Exception:
        barrier.wait()
        try:
            return task(i)
        except Exception as exc:  # collected for assertions
            return exc

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(run, range(n)))


def test_concurrent_deciders_on_one_recommendation_yield_one_decision(
    decision_uow: SqlUnitOfWork[DecisionPorts], app_engine: Engine, tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    handler = _handler(decision_uow)
    results = _race(
        4, lambda i: handler(actor(tenant_id=tenant_id, subject=f"u{i}@synthetic.test"), _cmd(rid))
    )

    successes = [r for r in results if isinstance(r, DecisionOutcome)]
    failures = [r for r in results if not isinstance(r, DecisionOutcome)]
    assert len(successes) == 1
    assert all(isinstance(f, RecommendationNotPending) for f in failures), failures
    assert count_rows(app_engine, tenant_id, "recommendation.decision") == 1
    assert count_rows(app_engine, tenant_id, "ledger.entry") == 1


def test_concurrent_retries_with_one_key_record_once(
    decision_uow: SqlUnitOfWork[DecisionPorts], app_engine: Engine, tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    handler, cmd = _handler(decision_uow), _cmd(rid)
    results = _race(4, lambda _: handler(actor(tenant_id=tenant_id), cmd))
    assert all(isinstance(r, DecisionOutcome) for r in results), results
    outcomes = [r for r in results if isinstance(r, DecisionOutcome)]
    assert sorted(o.replayed for o in outcomes) == [False, True, True, True]
    assert len({o.decision.id for o in outcomes}) == 1
    assert count_rows(app_engine, tenant_id, "ledger.entry") == 1


@pytest.mark.invariant("I-L4")
def test_concurrent_appends_keep_one_valid_chain_per_tenant(
    decision_uow: SqlUnitOfWork[DecisionPorts], tenant_id: UUID
) -> None:
    rids = [seed_recommendation(decision_uow, tenant_id) for _ in range(8)]
    handler = _handler(decision_uow)
    results = _race(8, lambda i: handler(actor(tenant_id=tenant_id), _cmd(rids[i])))
    assert all(isinstance(r, DecisionOutcome) for r in results), results
    entries = _ledger(decision_uow, tenant_id)
    assert [e.sequence for e in entries] == list(range(1, 9))
    assert first_invalid_sequence(entries) is None
    assert {e.subject_id for e in entries} == {
        r.decision.id for r in results if isinstance(r, DecisionOutcome)
    }


def test_lock_timeout_is_a_retryable_conflict(
    db_settings: Settings,
    app_engine: Engine,
    decision_uow: SqlUnitOfWork[DecisionPorts],
    tenant_id: UUID,
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    impatient = SqlUnitOfWork(
        app_engine, bind_decision_ports, lock_timeout_ms=200, statement_timeout_ms=5_000
    )
    with app_engine.connect() as holder, holder.begin():
        set_tenant(holder, tenant_id)
        holder.execute(
            text("SELECT 1 FROM recommendation.recommendation WHERE id = :r FOR UPDATE"), {"r": rid}
        )
        with pytest.raises(TransactionConflict) as info:
            _handler(impatient)(actor(tenant_id=tenant_id), _cmd(rid))
    assert info.value.extensions == {"retryable": True, "reason": "lock_not_available"}
    _assert_nothing_written(app_engine, decision_uow, tenant_id, rid)


# ---------------------------------------------------------------- tenancy


def test_other_tenants_recommendation_is_invisible(
    decision_uow: SqlUnitOfWork[DecisionPorts], app_engine: Engine, tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    with pytest.raises(RecommendationNotFound):
        _handler(decision_uow)(actor(tenant_id=uuid4()), _cmd(rid))
    _assert_nothing_written(app_engine, decision_uow, tenant_id, rid)
    assert RecommendationState.PROPOSED.value == _state(decision_uow, tenant_id, rid)[0]
