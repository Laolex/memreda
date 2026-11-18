"""Tenant identity types (pure; no framework or database imports)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID


class DataOrigin(StrEnum):
    """What kind of data a tenant holds.

    ``demonstration`` tenants are created by the demo seeder and hold synthetic data
    only; every screen that shows their data says so. ``live`` tenants are real
    retailers. The label is set when the tenant is created and cannot be changed
    through the application.
    """

    LIVE = "live"
    DEMONSTRATION = "demonstration"


@dataclass(frozen=True, slots=True)
class Tenant:
    id: UUID
    name: str
    data_origin: DataOrigin
    created_at: datetime


class TenantRepository(Protocol):
    """Bound to one tenant and one open transaction."""

    def get(self) -> Tenant | None: ...
