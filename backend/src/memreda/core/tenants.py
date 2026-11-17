"""Tenant provisioning. An operator action, not an HTTP endpoint (ADR 0003).

Runs as the application role: the RLS policy on ``core.tenant`` only lets a
transaction insert the tenant whose id it has set as ``app.tenant_id``.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import Engine, text

from memreda.core.clock import Clock


def create_tenant(engine: Engine, name: str, clock: Clock, tenant_id: UUID | None = None) -> UUID:
    cleaned = " ".join(name.split())
    if not 1 <= len(cleaned) <= 200:
        raise ValueError("tenant name must be 1-200 characters")
    new_id = tenant_id or uuid4()
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(new_id)})
        conn.execute(
            text("INSERT INTO core.tenant (id, name, created_at) VALUES (:id, :name, :at)"),
            {"id": new_id, "name": cleaned, "at": clock.now()},
        )
    return new_id
