"""Request authentication.

The identity provider is not chosen yet (design decision D-7). Until then:

* ``RejectAllAuthenticator`` is used whenever development authentication is
  off, including in production. Every protected route returns 401.
* ``DevTokenAuthenticator`` accepts HMAC-signed development tokens. It can
  only be constructed when ``MEMREDA_ENV`` is ``dev`` or ``test``.

Token format (header ``Authorization: Dev <token>``)::

    <base64url(claims JSON)>.<base64url(HMAC-SHA256(secret, claims part))>

Claims: ``sub``, ``tenant_id``, ``kind`` (human|service), ``roles``, ``exp``
(Unix seconds). All are required and unknown claims are rejected, so the
actor's identity is always explicit.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from memreda.core.clock import Clock
from memreda.core.config import Environment
from memreda.core.errors import AuthenticationRequired, PermissionDenied
from memreda.core.identity import Actor, ActorKind, Role

DEV_SCHEME = "Dev"
MIN_DEV_SECRET_LENGTH = 32


class Authenticator(Protocol):
    def authenticate(self, authorization: str | None) -> Actor:
        """Return the actor or raise ``AuthenticationRequired``."""
        ...


class RejectAllAuthenticator:
    """No identity provider is configured: nobody is authenticated."""

    def authenticate(self, authorization: str | None) -> Actor:
        raise AuthenticationRequired(
            "unauthenticated", "No authentication method is configured for this environment."
        )


class DevTokenClaims(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sub: str = Field(min_length=1, max_length=200)
    tenant_id: UUID
    kind: ActorKind
    roles: tuple[Role, ...]
    exp: int = Field(gt=0)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: bytes, message: bytes) -> bytes:
    return hmac.new(secret, message, hashlib.sha256).digest()


def issue_dev_token(secret: str, claims: DevTokenClaims) -> str:
    """Create a development token. Used by tests and ``python -m memreda.devtoken``."""
    body = _b64encode(json.dumps(claims.model_dump(mode="json"), sort_keys=True).encode())
    signature = _b64encode(_sign(secret.encode(), body.encode("ascii")))
    return f"{body}.{signature}"


def verify_signed_token(
    secret: bytes, authorization: str | None, scheme: str, clock: Clock
) -> DevTokenClaims:
    """Check scheme, HMAC signature, claims and expiry of a signed token. Shared by the
    development and the demo authenticators; raises ``AuthenticationRequired``."""
    if not authorization:
        raise AuthenticationRequired("unauthenticated", "Credentials are required.")
    given_scheme, _, token = authorization.partition(" ")
    if given_scheme != scheme or not token:
        raise AuthenticationRequired("invalid_credentials", "Unsupported credentials.")
    body, sep, signature = token.strip().partition(".")
    if not sep:
        raise AuthenticationRequired("invalid_credentials", "Malformed token.")
    try:
        given = _b64decode(signature)
        raw_claims = _b64decode(body)
    except (binascii.Error, ValueError):
        raise AuthenticationRequired("invalid_credentials", "Malformed token.") from None
    if not hmac.compare_digest(given, _sign(secret, body.encode("ascii"))):
        raise AuthenticationRequired("invalid_credentials", "Invalid token signature.")
    try:
        claims = DevTokenClaims.model_validate_json(raw_claims)
    except ValidationError:
        raise AuthenticationRequired("invalid_credentials", "Invalid token claims.") from None
    if datetime.fromtimestamp(claims.exp, UTC) <= clock.now():
        raise AuthenticationRequired("expired_credentials", "Token has expired.")
    return claims


class DevTokenAuthenticator:
    def __init__(self, secret: str, clock: Clock, env: Environment) -> None:
        # Defence in depth: Settings already refuses this combination.
        if env not in ("dev", "test"):
            raise RuntimeError("development authentication is forbidden outside dev and test")
        if len(secret) < MIN_DEV_SECRET_LENGTH:
            raise ValueError(f"dev auth secret must be at least {MIN_DEV_SECRET_LENGTH} chars")
        self._secret = secret.encode()
        self._clock = clock

    def authenticate(self, authorization: str | None) -> Actor:
        claims = verify_signed_token(self._secret, authorization, DEV_SCHEME, self._clock)
        try:
            return Actor(
                subject=claims.sub,
                tenant_id=claims.tenant_id,
                kind=claims.kind,
                roles=frozenset(claims.roles),
                auth_method="dev-token",
            )
        except ValueError:
            raise AuthenticationRequired("invalid_credentials", "Invalid token claims.") from None


def current_actor(request: Request) -> Actor:
    """FastAPI dependency: the authenticated actor, or a 401 problem response."""
    authenticator: Authenticator = request.app.state.authenticator
    return authenticator.authenticate(request.headers.get("Authorization"))


CurrentActor = Annotated[Actor, Depends(current_actor)]


def require_any_role(*roles: Role) -> Callable[[Actor], Actor]:
    """FastAPI dependency factory: the actor must hold at least one of ``roles``."""

    def dependency(actor: CurrentActor) -> Actor:
        if not actor.has_any_role(*roles):
            raise PermissionDenied("insufficient_role", "Your role does not permit this action.")
        return actor

    return dependency


# ---------------------------------------------------------------- demo access (Kiroween)
DEMO_SCHEME = "Demo"
DEMO_ROLES = frozenset({Role.ANALYST, Role.VIEWER})  # never approver or admin
DEMO_SUBJECT = "judge@demo.memreda"


class DemoTokenAuthenticator:
    """Tokens for the public demonstration (docs/deploy-demo.md). Separate secret and scheme
    from development tokens; every token is pinned to ONE tenant, which the sign-in endpoint
    only accepts when that tenant's ``data_origin`` is ``demonstration``. Human actor,
    analyst or viewer only: a demo visitor can upload and forecast, never approve."""

    def __init__(self, secret: str, tenant_id: UUID, clock: Clock) -> None:
        if len(secret) < MIN_DEV_SECRET_LENGTH:
            raise ValueError(f"demo secret must be at least {MIN_DEV_SECRET_LENGTH} chars")
        self._secret = secret.encode()
        self._tenant = tenant_id
        self._clock = clock

    def issue(self, ttl_seconds: int) -> tuple[str, datetime]:
        expires = self._clock.now() + timedelta(seconds=ttl_seconds)
        claims = DevTokenClaims(
            sub=DEMO_SUBJECT,
            tenant_id=self._tenant,
            kind=ActorKind.HUMAN,
            roles=(Role.ANALYST,),
            exp=int(expires.timestamp()),
        )
        body = _b64encode(json.dumps(claims.model_dump(mode="json"), sort_keys=True).encode())
        signature = _b64encode(_sign(self._secret, body.encode("ascii")))
        return f"{DEMO_SCHEME} {body}.{signature}", expires

    def authenticate(self, authorization: str | None) -> Actor:
        claims = verify_signed_token(self._secret, authorization, DEMO_SCHEME, self._clock)
        if claims.tenant_id != self._tenant or claims.kind is not ActorKind.HUMAN:
            raise AuthenticationRequired("invalid_credentials", "Invalid token claims.")
        if not claims.roles or not set(claims.roles) <= DEMO_ROLES:
            raise AuthenticationRequired("invalid_credentials", "Invalid token claims.")
        return Actor(
            subject=claims.sub,
            tenant_id=claims.tenant_id,
            kind=claims.kind,
            roles=frozenset(claims.roles),
            auth_method="demo-token",
        )
