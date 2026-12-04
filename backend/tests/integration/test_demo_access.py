"""Demo access over HTTP (docs/deploy-demo.md). Synthetic tenants only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from memreda.app import create_app
from memreda.application.demo_access import MAX_FAILURES
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.tenancy import DataOrigin
from memreda.core.tenants import create_tenant
from tests.factories import DEV_SECRET, T0, dev_token

PASSWORD = "synthetic-demo-password-0001"
SECRET = "demo-signing-secret-synthetic-0123456789"
URL = "/api/v1/demo-access/session"


@pytest.fixture
def demo_tenant(app_engine: Engine) -> UUID:
    return create_tenant(
        app_engine, "Synthetic demo", FixedClock(T0), data_origin=DataOrigin.DEMONSTRATION
    )


def demo_client(db_settings: Settings, engine: Engine, tenant: UUID, tmp_path: Path) -> TestClient:
    settings = Settings(
        env="prod",
        db_name=db_settings.db_name,
        demo_access_enabled=True,
        demo_access_password=SecretStr(PASSWORD),
        demo_access_secret=SecretStr(SECRET),
        demo_tenant_id=tenant,
        object_store_path=tmp_path / "objects",
    )
    return TestClient(create_app(settings, engine=engine, clock=FixedClock(T0)),
                      raise_server_exceptions=False)  # fmt: skip


@pytest.fixture
def client_demo(
    db_settings: Settings, app_engine: Engine, demo_tenant: UUID, tmp_path: Path
) -> Iterator[TestClient]:
    with demo_client(db_settings, app_engine, demo_tenant, tmp_path) as c:
        yield c


def test_the_password_gives_a_token_for_the_demo_tenant_only(
    client_demo: TestClient, demo_tenant: UUID
) -> None:
    assert client_demo.get("/api/v1/demo-access").json() == {"enabled": True}
    response = client_demo.post(URL, json={"password": PASSWORD})
    assert response.status_code == 200, response.text
    session = response.json()
    assert session["tenant_id"] == str(demo_tenant)
    assert session["authorization"].startswith("Demo ")
    me = client_demo.get("/api/v1/me", headers={"Authorization": session["authorization"]})
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["tenant_id"] == str(demo_tenant)
    assert body["data_origin"] == "demonstration"
    assert body["roles"] == ["analyst"]
    assert body["auth_method"] == "demo-token"


def test_a_wrong_password_is_refused_and_repeated_failures_block_even_the_right_one(
    client_demo: TestClient,
) -> None:
    wrong = client_demo.post(URL, json={"password": "not-the-password"})
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "invalid_password"
    for _attempt in range(MAX_FAILURES - 1):
        client_demo.post(URL, json={"password": "still-wrong"})
    blocked = client_demo.post(URL, json={"password": PASSWORD})
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "too_many_attempts"


def test_development_tokens_do_not_work_on_a_demo_deployment(
    client_demo: TestClient, demo_tenant: UUID
) -> None:
    forged = dev_token(tenant_id=demo_tenant, secret=DEV_SECRET)
    response = client_demo.get("/api/v1/me", headers={"Authorization": forged})
    assert response.status_code == 401


def test_demo_access_never_opens_a_live_tenant(
    db_settings: Settings, app_engine: Engine, tmp_path: Path
) -> None:
    live = create_tenant(app_engine, "Synthetic live tenant", FixedClock(T0))
    with demo_client(db_settings, app_engine, live, tmp_path) as client:
        response = client.post(URL, json={"password": PASSWORD})
    assert response.status_code == 404
    assert "authorization" not in response.json()


def test_extra_fields_are_refused_and_a_normal_deployment_has_no_demo_access(
    client_demo: TestClient, client: TestClient
) -> None:
    assert client_demo.post(URL, json={"password": PASSWORD, "role": "admin"}).status_code == 422
    assert client.get("/api/v1/demo-access").json() == {"enabled": False}
    assert client.post(URL, json={"password": PASSWORD}).status_code == 404
