"""Shared application-layer errors and authorization helpers."""

from __future__ import annotations

from typing import Any

from memreda.core.errors import DomainError, PermissionDenied
from memreda.core.identity import Actor, Role

MAX_PAGE = 500
READ_ROLES = (Role.VIEWER, Role.ANALYST, Role.APPROVER, Role.ADMIN)
WRITE_ROLES = (Role.ANALYST, Role.ADMIN)


class NotFound(DomainError):
    """Unknown id, or another tenant's id: both are 404 (no existence disclosure)."""

    def __init__(self, entity: str) -> None:
        title = entity.replace("_", " ").capitalize() + " not found"
        super().__init__(f"{entity}_not_found", 404, title)


class Conflict(DomainError):
    def __init__(self, code: str, title: str, **extensions: Any) -> None:
        super().__init__(code, 409, title, **extensions)


class Invalid(DomainError):
    def __init__(self, code: str, detail: str, **extensions: Any) -> None:
        super().__init__(code, 422, "Invalid request", detail, **extensions)


def require_roles(actor: Actor, roles: tuple[Role, ...]) -> None:
    if not actor.has_any_role(*roles):
        raise PermissionDenied("insufficient_role", "Your role does not permit this action.")


def page_size(limit: int) -> int:
    if not 1 <= limit <= MAX_PAGE:
        raise Invalid("invalid_page_size", f"limit must be between 1 and {MAX_PAGE}")
    return limit
