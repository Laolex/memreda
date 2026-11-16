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
from datetime import UTC, datetime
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
        if not authorization:
            raise AuthenticationRequired("unauthenticated", "Credentials are required.")
        scheme, _, token = authorization.partition(" ")
        if scheme != DEV_SCHEME or not token:
            raise AuthenticationRequired("invalid_credentials", "Unsupported credentials.")
        body, sep, signature = token.strip().partition(".")
        if not sep:
            raise AuthenticationRequired("invalid_credentials", "Malformed token.")
        try:
            given = _b64decode(signature)
            raw_claims = _b64decode(body)
        except (binascii.Error, ValueError):
            raise AuthenticationRequired("invalid_credentials", "Malformed token.") from None
        if not hmac.compare_digest(given, _sign(self._secret, body.encode("ascii"))):
            raise AuthenticationRequired("invalid_credentials", "Invalid token signature.")
        try:
            claims = DevTokenClaims.model_validate_json(raw_claims)
        except ValidationError:
            raise AuthenticationRequired("invalid_credentials", "Invalid token claims.") from None
        if datetime.fromtimestamp(claims.exp, UTC) <= self._clock.now():
            raise AuthenticationRequired("expired_credentials", "Token has expired.")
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
