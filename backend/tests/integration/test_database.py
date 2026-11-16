"""Database connectivity and application-role privileges."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import ProgrammingError

from memreda.app import create_app
from memreda.core.config import Settings

MODULE_SCHEMAS = ["core", "catalog", "ingestion", "recommendation", "ledger"]


def test_server_is_postgresql_16(app_conn: Connection) -> None:
    version_num = app_conn.execute(text("SHOW server_version_num")).scalar_one()
    assert 160000 <= int(version_num) < 170000


def test_app_connects_as_unprivileged_role(app_conn: Connection, db_settings: Settings) -> None:
    row = app_conn.execute(
        text(
            "SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
            "FROM pg_roles WHERE rolname = current_user"
        )
    ).one()
    assert row.current_user == db_settings.db_app_user
    assert row.rolsuper is False
    assert row.rolcreatedb is False
    assert row.rolcreaterole is False
    assert row.rolbypassrls is False


def test_timestamptz_is_read_as_aware_instant(app_conn: Connection) -> None:
    """architecture.md: timestamps are timestamptz and never naive."""
    value = app_conn.execute(text("SELECT TIMESTAMPTZ '2026-01-01 12:00:00+01'")).scalar_one()
    assert value.tzinfo is not None
    assert value == datetime(2026, 1, 1, 11, 0, tzinfo=UTC)


@pytest.mark.parametrize("schema", MODULE_SCHEMAS)
def test_app_role_has_usage_on_module_schemas(app_conn: Connection, schema: str) -> None:
    allowed = app_conn.execute(
        text("SELECT has_schema_privilege(:s, 'USAGE'), has_schema_privilege(:s, 'CREATE')"),
        {"s": schema},
    ).one()
    assert tuple(allowed) == (True, False)


@pytest.mark.parametrize("schema", ["public", *MODULE_SCHEMAS])
def test_app_role_cannot_run_ddl(app_engine: Engine, schema: str) -> None:
    with app_engine.connect() as conn, pytest.raises(ProgrammingError) as exc_info:
        conn.execute(text(f"CREATE TABLE {schema}.ddl_probe (id int)"))
    assert isinstance(exc_info.value.orig, pg_errors.InsufficientPrivilege)


def test_readyz_is_ok_with_real_database(db_settings: Settings, app_engine: Engine) -> None:
    with TestClient(create_app(db_settings, engine=app_engine)) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}
