"""Small builders shared by tests. All values are synthetic."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from memreda.core.auth import DevTokenClaims, issue_dev_token
from memreda.core.identity import Actor, ActorKind, Role

T0 = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
DEV_SECRET = "synthetic-test-secret-0123456789abcdef"


def actor(
    *,
    tenant_id: UUID | None = None,
    kind: ActorKind = ActorKind.HUMAN,
    roles: tuple[Role, ...] = (Role.APPROVER,),
    subject: str = "approver@synthetic.test",
) -> Actor:
    return Actor(
        subject=subject,
        tenant_id=tenant_id or uuid4(),
        kind=kind,
        roles=frozenset(roles),
        auth_method="test",
    )


def content_hash(label: str) -> str:
    return hashlib.sha256(f"synthetic:{label}".encode()).hexdigest()


def dev_token(
    *,
    tenant_id: UUID,
    sub: str = "approver@synthetic.test",
    kind: ActorKind = ActorKind.HUMAN,
    roles: tuple[Role, ...] = (Role.APPROVER,),
    expires_at: datetime | None = None,
    secret: str = DEV_SECRET,
) -> str:
    claims = DevTokenClaims(
        sub=sub,
        tenant_id=tenant_id,
        kind=kind,
        roles=roles,
        exp=int((expires_at or T0 + timedelta(hours=1)).timestamp()),
    )
    return f"Dev {issue_dev_token(secret, claims)}"
