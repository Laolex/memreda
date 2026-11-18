"""Tenant provisioning and lookup. Provisioning is an operator action, not an HTTP
endpoint (ADR 0003).

Runs as the application role: the RLS policy on ``core.tenant`` only lets a
transaction insert or read the tenant whose id it has set as ``app.tenant_id``.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from memreda.core.clock import Clock
from memreda.core.tenancy import DataOrigin, Tenant


def create_tenant(
    engine: Engine,
    name: str,
    clock: Clock,
    tenant_id: UUID | None = None,
    data_origin: DataOrigin = DataOrigin.LIVE,
) -> UUID:
    cleaned = " ".join(name.split())
    if not 1 <= len(cleaned) <= 200:
        raise ValueError("tenant name must be 1-200 characters")
    new_id = tenant_id or uuid4()
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(new_id)})
        conn.execute(
            text(
                "INSERT INTO core.tenant (id, name, data_origin, created_at)"
                " VALUES (:id, :name, :origin, :at)"
            ),
            {"id": new_id, "name": cleaned, "origin": data_origin.value, "at": clock.now()},
        )
    return new_id


class SqlTenantRepository:
    def __init__(self, conn: Connection, tenant_id: UUID) -> None:
        self._conn = conn
        self._tenant_id = tenant_id

    def get(self) -> Tenant | None:
        row = self._conn.execute(
            text("SELECT id, name, data_origin, created_at FROM core.tenant WHERE id = :t"),
            {"t": self._tenant_id},
        ).first()
        if row is None:
            return None
        return Tenant(row.id, row.name, DataOrigin(row.data_origin), row.created_at)
