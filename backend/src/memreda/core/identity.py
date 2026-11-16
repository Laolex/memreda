"""Who is acting. Framework-free so domain and application code can use it."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Role(StrEnum):
    VIEWER = "viewer"
    ANALYST = "analyst"
    APPROVER = "approver"
    ADMIN = "admin"


class ActorKind(StrEnum):
    HUMAN = "human"
    SERVICE = "service"


@dataclass(frozen=True, slots=True)
class Actor:
    """An authenticated principal. There is no anonymous or default Actor."""

    subject: str
    tenant_id: UUID
    kind: ActorKind
    roles: frozenset[Role]
    auth_method: str

    def __post_init__(self) -> None:
        if not self.subject.strip():
            raise ValueError("actor subject must be non-empty")
        if not self.auth_method:
            raise ValueError("actor auth_method must be non-empty")
        # security.md: service accounts cannot hold approver.
        if self.kind is ActorKind.SERVICE and Role.APPROVER in self.roles:
            raise ValueError("service actors cannot hold the approver role")

    @property
    def is_human(self) -> bool:
        return self.kind is ActorKind.HUMAN

    def has_any_role(self, *roles: Role) -> bool:
        return not self.roles.isdisjoint(roles)
