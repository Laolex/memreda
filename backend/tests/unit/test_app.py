"""Application startup, health endpoints, and problem+json error handling.

No database is needed: the engine points at a closed local port, which also
verifies that startup does not open a database connection.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from sqlalchemy import Engine

from memreda.app import create_app
from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.problems import CORRELATION_HEADER, PROBLEM_MEDIA_TYPE, DomainError

# Port 1 (tcpmux) is privileged and not normally listening, so connects are refused fast.
UNREACHABLE = Settings(env="test", db_port=1, db_connect_timeout_seconds=1)


@pytest.fixture
def engine() -> Iterator[Engine]:
    eng = create_db_engine(UNREACHABLE)
    yield eng
    eng.dispose()


class _Payload(BaseModel):
    quantity: int


def _app_with_test_routes(engine: Engine) -> FastAPI:
    app = create_app(UNREACHABLE, engine=engine)

    @app.post("/_test/validate")
    def validate(payload: _Payload) -> dict[str, int]:
        return {"quantity": payload.quantity}

    @app.get("/_test/domain-error")
    def domain_error() -> None:
        raise DomainError("duplicate_sku", 409, "Duplicate SKU", detail="SKU exists", sku="A1")

    @app.get("/_test/crash")
    def crash() -> None:
        raise RuntimeError("secret internal detail")

    return app


@pytest.fixture
def client(engine: Engine) -> Iterator[TestClient]:
    with TestClient(_app_with_test_routes(engine), raise_server_exceptions=False) as c:
        yield c


def _assert_problem(response: object, status: int, code: str) -> dict[str, object]:
    from httpx2 import Response

    assert isinstance(response, Response)
    assert response.status_code == status
    assert response.headers["content-type"] == PROBLEM_MEDIA_TYPE
    body = response.json()
    assert body["status"] == status
    assert body["code"] == code
    assert {"type", "title", "instance", "correlation_id"} <= body.keys()
    assert response.headers[CORRELATION_HEADER] == body["correlation_id"]
    return dict(body)


def test_app_starts_and_shuts_down_without_database(engine: Engine) -> None:
    app = create_app(UNREACHABLE, engine=engine)
    with TestClient(app) as c:  # runs lifespan startup and shutdown
        assert c.get("/healthz").status_code == 200
    assert app.state.settings is UNREACHABLE


def test_healthz_reports_ok_and_version(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}
    assert CORRELATION_HEADER in response.headers


def test_readyz_returns_503_problem_when_database_is_unreachable(client: TestClient) -> None:
    body = _assert_problem(client.get("/readyz"), 503, "database_unavailable")
    assert "detail" not in body  # no host, user, or driver message leaks


def test_unknown_route_is_problem_json(client: TestClient) -> None:
    _assert_problem(client.get("/nope"), 404, "not_found")


def test_wrong_method_is_problem_json(client: TestClient) -> None:
    _assert_problem(client.post("/healthz"), 405, "method_not_allowed")


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    response = client.post("/_test/validate", json={"quantity": "=HYPERLINK(evil)"})
    body = _assert_problem(response, 422, "validation_error")
    assert "HYPERLINK" not in response.text
    errors = body["errors"]
    assert isinstance(errors, list)
    assert errors[0]["loc"] == ["body", "quantity"]


def test_domain_error_carries_code_and_extensions(client: TestClient) -> None:
    body = _assert_problem(client.get("/_test/domain-error"), 409, "duplicate_sku")
    assert body["detail"] == "SKU exists"
    assert body["sku"] == "A1"


def test_unexpected_error_is_generic_500(client: TestClient) -> None:
    response = client.get("/_test/crash")
    _assert_problem(response, 500, "internal_error")
    assert "secret internal detail" not in response.text


def test_correlation_ids_are_unique_per_request(client: TestClient) -> None:
    ids = {client.get("/healthz").headers[CORRELATION_HEADER] for _ in range(5)}
    assert len(ids) == 5


def test_api_docs_disabled_in_production(engine: Engine) -> None:
    app = create_app(Settings(env="prod"), engine=engine)
    with TestClient(app) as c:
        assert c.get("/openapi.json").status_code == 404
        assert c.get("/docs").status_code == 404


def test_create_app_rejects_dev_auth_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMREDA_ENV", "prod")
    monkeypatch.setenv("MEMREDA_DEV_AUTH_ENABLED", "true")
    with pytest.raises(ValidationError):
        create_app()


def test_production_process_fails_to_start_with_dev_auth() -> None:
    """The real server entrypoint (uvicorn --factory) exits non-zero."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMREDA_")}
    env |= {"MEMREDA_ENV": "prod", "MEMREDA_DEV_AUTH_ENABLED": "true"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "memreda.app:create_app",
            "--factory",
            "--port",
            "0",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert "only allowed when MEMREDA_ENV is dev or test" in result.stderr
