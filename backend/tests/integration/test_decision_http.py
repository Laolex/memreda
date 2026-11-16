"""The decision endpoint end to end: dev authentication, HTTP, PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from memreda.app import create_app
from memreda.application.unit_of_work import DecisionPorts
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.identity import Role
from memreda.core.unit_of_work import SqlUnitOfWork
from tests.factories import DEV_SECRET, T0, dev_token
from tests.integration.conftest import count_rows, seed_recommendation


@pytest.fixture
def client(db_settings: Settings, app_engine: Engine) -> Iterator[TestClient]:
    settings = Settings(
        env="test",
        db_name=db_settings.db_name,
        dev_auth_enabled=True,
        dev_auth_secret=SecretStr(DEV_SECRET),
    )
    with TestClient(create_app(settings, engine=app_engine, clock=FixedClock(T0))) as c:
        yield c


def _post(
    client: TestClient,
    rid: UUID,
    *,
    token: str | None,
    key: UUID | None = None,
    body: dict[str, object] | None = None,
) -> tuple[int, dict[str, object]]:
    headers = {"Idempotency-Key": str(key or uuid4())}
    if token:
        headers["Authorization"] = token
    response = client.post(
        f"/api/v1/recommendations/{rid}/decisions",
        json=body or {"action": "approve", "expected_version": 1},
        headers=headers,
    )
    return response.status_code, response.json()


@pytest.mark.invariant("I-L1")
def test_unauthenticated_request_never_records_a_decision(
    client: TestClient,
    decision_uow: SqlUnitOfWork[DecisionPorts],
    app_engine: Engine,
    tenant_id: UUID,
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    assert _post(client, rid, token=None)[0] == 401
    forged = dev_token(tenant_id=tenant_id, secret="attacker-synthetic-secret-0123456789")
    assert _post(client, rid, token=forged)[0] == 401
    viewer = dev_token(tenant_id=tenant_id, roles=(Role.VIEWER,))
    assert _post(client, rid, token=viewer)[0] == 403
    assert count_rows(app_engine, tenant_id, "recommendation.decision") == 0
    assert count_rows(app_engine, tenant_id, "ledger.entry") == 0


def test_human_approver_records_decision_and_retry_replays(
    client: TestClient,
    decision_uow: SqlUnitOfWork[DecisionPorts],
    app_engine: Engine,
    tenant_id: UUID,
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    token, key = dev_token(tenant_id=tenant_id, sub="ada@synthetic.test"), uuid4()

    status, body = _post(client, rid, token=token, key=key)
    assert status == 201
    assert body["resulting_state"] == "approved"
    assert body["actor_subject"] == "ada@synthetic.test"
    assert body["replayed"] is False
    ledger_entry = body["ledger_entry"]
    assert isinstance(ledger_entry, dict)
    assert (ledger_entry["sequence"], ledger_entry["prev_hash"]) == (1, "0" * 64)
    assert len(ledger_entry["entry_hash"]) == 64

    status, replay = _post(client, rid, token=token, key=key)
    assert status == 200
    assert replay["decision_id"] == body["decision_id"]
    assert replay["replayed"] is True

    status, problem = _post(
        client, rid, token=token, body={"action": "approve", "expected_version": 2}
    )
    assert (status, problem["code"]) == (409, "recommendation_not_pending")
    assert count_rows(app_engine, tenant_id, "recommendation.decision") == 1
    assert count_rows(app_engine, tenant_id, "ledger.entry") == 1


@pytest.mark.parametrize(
    "body",
    [
        {"action": "approve"},
        {"action": "approve", "expected_version": 0},
        {"action": "approve_all", "expected_version": 1},
        {"action": "approve", "expected_version": 1, "actor": "someone-else"},
    ],
)
def test_invalid_requests_are_rejected(
    client: TestClient,
    decision_uow: SqlUnitOfWork[DecisionPorts],
    tenant_id: UUID,
    body: dict[str, object],
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    status, problem = _post(client, rid, token=dev_token(tenant_id=tenant_id), body=body)
    assert (status, problem["code"]) == (422, "validation_error")


def test_idempotency_key_header_is_required(
    client: TestClient, decision_uow: SqlUnitOfWork[DecisionPorts], tenant_id: UUID
) -> None:
    rid = seed_recommendation(decision_uow, tenant_id)
    response = client.post(
        f"/api/v1/recommendations/{rid}/decisions",
        json={"action": "approve", "expected_version": 1},
        headers={"Authorization": dev_token(tenant_id=tenant_id)},
    )
    assert response.status_code == 422
