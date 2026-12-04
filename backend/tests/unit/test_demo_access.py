"""Demo access settings and tokens (docs/deploy-demo.md). Synthetic values only."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from memreda.core.auth import (
    DEMO_SCHEME,
    DemoTokenAuthenticator,
    DevTokenClaims,
    issue_dev_token,
    verify_signed_token,
)
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.errors import AuthenticationRequired
from memreda.core.identity import ActorKind, Role
from tests.factories import T0

SECRET = "demo-signing-secret-synthetic-0123456789"
PASSWORD = "synthetic-demo-password-0001"
TENANT = uuid4()


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "env": "prod",
        "demo_access_enabled": True,
        "demo_access_password": SecretStr(PASSWORD),
        "demo_access_secret": SecretStr(SECRET),
        "demo_tenant_id": TENANT,
    }
    return Settings(**(base | kw))


def test_demo_access_is_allowed_in_production_when_complete() -> None:
    assert settings().demo_access_enabled


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"demo_access_password": SecretStr("short")}, "PASSWORD of at least 20"),
        ({"demo_access_secret": SecretStr("x" * 31)}, "SECRET of at least 32"),
        ({"demo_access_secret": SecretStr(PASSWORD + "-and-more-than-32")}, None),
        ({"demo_tenant_id": None}, "TENANT_ID is required"),
        ({"env": "dev", "dev_auth_enabled": True, "dev_auth_secret": SecretStr(SECRET)},
         "cannot both be enabled"),
    ],
)  # fmt: skip
def test_incomplete_or_conflicting_demo_settings_are_refused(
    changes: dict[str, Any], message: str | None
) -> None:
    if message is None:  # a long distinct secret is fine
        assert settings(**changes).demo_access_enabled
        return
    with pytest.raises(ValidationError, match=message):
        settings(**changes)


def test_the_password_cannot_double_as_the_signing_secret() -> None:
    same = "synthetic-shared-value-0123456789abcdef"
    with pytest.raises(ValidationError, match="must differ"):
        settings(demo_access_password=SecretStr(same), demo_access_secret=SecretStr(same))


def test_a_demo_token_is_pinned_to_its_tenant_and_carries_no_approval_role() -> None:
    clock = FixedClock(T0)
    auth = DemoTokenAuthenticator(SECRET, TENANT, clock)
    header, expires = auth.issue(3600)
    assert header.startswith(f"{DEMO_SCHEME} ")
    assert expires == T0 + timedelta(hours=1)
    actor = auth.authenticate(header)
    assert actor.tenant_id == TENANT
    assert actor.roles == frozenset({Role.ANALYST})
    assert actor.auth_method == "demo-token"
    clock.advance(timedelta(hours=1))
    with pytest.raises(AuthenticationRequired, match="expired"):
        auth.authenticate(header)


def forged(**claims: Any) -> str:
    values: dict[str, Any] = {"sub": "x@synthetic.test", "tenant_id": TENANT,
                              "kind": ActorKind.HUMAN, "roles": (Role.ANALYST,),
                              "exp": int((T0 + timedelta(hours=1)).timestamp())}  # fmt: skip
    return f"{DEMO_SCHEME} " + issue_dev_token(SECRET, DevTokenClaims(**(values | claims)))


@pytest.mark.parametrize(
    "header",
    [
        forged(tenant_id=uuid4()),  # another tenant, even with the right secret
        forged(roles=(Role.APPROVER,)),
        forged(roles=(Role.ANALYST, Role.ADMIN)),
        forged(kind=ActorKind.SERVICE),
        "Dev "
        + issue_dev_token(
            SECRET,
            DevTokenClaims(
                sub="d", tenant_id=TENANT, kind=ActorKind.HUMAN, roles=(Role.ANALYST,), exp=2**31
            ),
        ),
        f"{DEMO_SCHEME} not-a-token",
        None,
    ],
    ids=["other_tenant", "approver", "admin", "service", "dev_scheme", "malformed", "missing"],
)
def test_tokens_outside_the_demo_boundary_are_refused(header: str | None) -> None:
    with pytest.raises(AuthenticationRequired):
        DemoTokenAuthenticator(SECRET, TENANT, FixedClock(T0)).authenticate(header)


def test_a_token_signed_with_another_secret_is_refused() -> None:
    other = DemoTokenAuthenticator("another-synthetic-secret-0123456789", TENANT, FixedClock(T0))
    header, _ = other.issue(3600)
    with pytest.raises(AuthenticationRequired) as caught:
        DemoTokenAuthenticator(SECRET, TENANT, FixedClock(T0)).authenticate(header)
    assert "signature" in (caught.value.detail or "")
    with pytest.raises(AuthenticationRequired):
        verify_signed_token(SECRET.encode(), header, "Dev", FixedClock(T0))
