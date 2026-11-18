"""Shared application-layer errors and authorization helpers."""

from __future__ import annotations

from datetime import datetime, timedelta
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


KNOWLEDGE_TICK = timedelta(microseconds=1)


def resolve_knowledge_time(now: datetime, as_of: datetime | None) -> datetime:
    """The knowledge time K a read uses (ADR 0004, I-D11).

    ``as_of`` is a logical ingestion time. It must be strictly earlier than the reader's
    clock reading: a commit that starts after this read is stamped at or after ``now``,
    so it can never be selected by K. Omitted means the latest instant before now.
    """
    knowledge = as_of if as_of is not None else now - KNOWLEDGE_TICK
    if knowledge.utcoffset() is None:
        raise Invalid("invalid_as_of", "as_of must include a UTC offset")
    if knowledge >= now:
        raise Invalid("as_of_in_future", "as_of must be earlier than the current time")
    return knowledge


def page_size(limit: int) -> int:
    if not 1 <= limit <= MAX_PAGE:
        raise Invalid("invalid_page_size", f"limit must be between 1 and {MAX_PAGE}")
    return limit
