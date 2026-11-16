"""Development authentication: token checks and the production restriction."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine

from memreda.app import create_app
from memreda.core.auth import DevTokenAuthenticator, RejectAllAuthenticator
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.errors import AuthenticationRequired
from memreda.core.identity import ActorKind, Role
from tests.factories import DEV_SECRET, T0, dev_token


@pytest.fixture
def authenticator() -> DevTokenAuthenticator:
    return DevTokenAuthenticator(DEV_SECRET, FixedClock(T0), "test")


def _code(authenticator: DevTokenAuthenticator, header: str | None) -> str:
    with pytest.raises(AuthenticationRequired) as info:
        authenticator.authenticate(header)
    return info.value.code


def test_valid_token_yields_explicit_actor(authenticator: DevTokenAuthenticator) -> None:
    tenant = uuid4()
    actor = authenticator.authenticate(dev_token(tenant_id=tenant, sub="ada@synthetic.test"))
    assert actor.subject == "ada@synthetic.test"
    assert actor.tenant_id == tenant
    assert actor.kind is ActorKind.HUMAN
    assert actor.roles == frozenset({Role.APPROVER})
    assert actor.auth_method == "dev-token"


@pytest.mark.parametrize("header", [None, "", "Dev", "Dev ", "Bearer abc", "Dev nodot"])
def test_missing_or_malformed_credentials_are_rejected(
    authenticator: DevTokenAuthenticator, header: str | None
) -> None:
    assert _code(authenticator, header) in {"unauthenticated", "invalid_credentials"}


def test_tampered_claims_are_rejected(authenticator: DevTokenAuthenticator) -> None:
    good = dev_token(tenant_id=uuid4(), roles=(Role.VIEWER,))
    forged = dev_token(tenant_id=uuid4(), roles=(Role.APPROVER,))
    # Forged claims with the original signature.
    mixed = f"{forged.split('.')[0]}.{good.split('.')[1]}"
    assert _code(authenticator, mixed) == "invalid_credentials"


def test_token_signed_with_another_secret_is_rejected(
    authenticator: DevTokenAuthenticator,
) -> None:
    other = dev_token(tenant_id=uuid4(), secret="another-synthetic-secret-0123456789")
    assert _code(authenticator, other) == "invalid_credentials"


def test_expired_token_is_rejected(authenticator: DevTokenAuthenticator) -> None:
    token = dev_token(tenant_id=uuid4(), expires_at=T0 - timedelta(seconds=1))
    assert _code(authenticator, token) == "expired_credentials"


def test_service_token_claiming_approver_is_rejected(
    authenticator: DevTokenAuthenticator,
) -> None:
    token = dev_token(tenant_id=uuid4(), kind=ActorKind.SERVICE, roles=(Role.APPROVER,))
    assert _code(authenticator, token) == "invalid_credentials"


def test_reject_all_authenticator_never_authenticates() -> None:
    with pytest.raises(AuthenticationRequired):
        RejectAllAuthenticator().authenticate(dev_token(tenant_id=uuid4()))


def test_dev_authenticator_cannot_be_built_for_production() -> None:
    with pytest.raises(RuntimeError, match="forbidden outside dev and test"):
        DevTokenAuthenticator(DEV_SECRET, FixedClock(T0), "prod")


def test_dev_auth_requires_a_long_secret() -> None:
    with pytest.raises(ValidationError, match="DEV_AUTH_SECRET"):
        Settings(env="dev", dev_auth_enabled=True)
    with pytest.raises(ValidationError, match="DEV_AUTH_SECRET"):
        Settings(env="dev", dev_auth_enabled=True, dev_auth_secret=SecretStr("short"))


def test_production_rejects_dev_auth_even_with_secret() -> None:
    with pytest.raises(ValidationError, match="only allowed when MEMREDA_ENV is dev or test"):
        Settings(env="prod", dev_auth_enabled=True, dev_auth_secret=SecretStr(DEV_SECRET))


# ---------------------------------------------------------------- HTTP level


@pytest.fixture
def engine() -> Iterator[Engine]:
    eng = create_db_engine(Settings(env="test", db_port=1, db_connect_timeout_seconds=1))
    yield eng
    eng.dispose()


DECISION_URL = f"/api/v1/recommendations/{uuid4()}/decisions"
BODY = {"action": "approve", "expected_version": 1}


def _post(client: TestClient, authorization: str | None) -> tuple[int, str]:
    headers = {"Idempotency-Key": str(uuid4())}
    if authorization is not None:
        headers["Authorization"] = authorization
    response = client.post(DECISION_URL, json=BODY, headers=headers)
    return response.status_code, response.json()["code"]


def test_production_app_rejects_valid_dev_tokens(engine: Engine) -> None:
    """In prod, no dev authenticator exists: even a correctly signed token is refused."""
    app = create_app(Settings(env="prod"), engine=engine, clock=FixedClock(T0))
    assert isinstance(app.state.authenticator, RejectAllAuthenticator)
    with TestClient(app) as client:
        assert _post(client, dev_token(tenant_id=uuid4())) == (401, "unauthenticated")


def test_decision_endpoint_requires_authentication(engine: Engine) -> None:
    settings = Settings(env="test", dev_auth_enabled=True, dev_auth_secret=SecretStr(DEV_SECRET))
    with TestClient(create_app(settings, engine=engine, clock=FixedClock(T0))) as client:
        status, code = _post(client, None)
        assert (status, code) == (401, "unauthenticated")
        response = client.post(DECISION_URL, json=BODY, headers={"Idempotency-Key": str(uuid4())})
        assert response.headers["WWW-Authenticate"].startswith("Dev")


@pytest.mark.parametrize(
    ("kind", "roles", "code"),
    [
        (ActorKind.HUMAN, (Role.VIEWER,), "approver_role_required"),
        (ActorKind.HUMAN, (Role.ANALYST, Role.ADMIN), "approver_role_required"),
        (ActorKind.SERVICE, (Role.ANALYST,), "human_approval_required"),
    ],
)
def test_non_approvers_are_forbidden_before_any_database_access(
    engine: Engine, kind: ActorKind, roles: tuple[Role, ...], code: str
) -> None:
    """The engine is unreachable, so a 403 proves no database work was attempted."""
    settings = Settings(env="test", dev_auth_enabled=True, dev_auth_secret=SecretStr(DEV_SECRET))
    with TestClient(create_app(settings, engine=engine, clock=FixedClock(T0))) as client:
        token = dev_token(tenant_id=uuid4(), kind=kind, roles=roles)
        assert _post(client, token) == (403, code)
