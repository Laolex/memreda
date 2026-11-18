"""Integration fixtures: a real PostgreSQL 16 test database (never SQLite).

Uses database ``<MEMREDA_DB_NAME>_test`` (override with MEMREDA_TEST_DB_NAME),
created by docker/postgres/initdb. Migrations run once per session as the
migrator role; tests connect as the application role.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from memreda.app import decision_unit_of_work
from memreda.application.unit_of_work import DecisionPorts
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.db import check_database, create_db_engine
from memreda.core.tenants import create_tenant
from memreda.core.unit_of_work import SqlUnitOfWork
from memreda.recommendation.api import NewRecommendation
from tests.factories import T0, content_hash

BACKEND = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.fspath)).is_relative_to(Path(__file__).parent):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def db_settings() -> Settings:
    base = Settings(env="test")
    name = os.environ.get("MEMREDA_TEST_DB_NAME", f"{base.db_name}_test")
    if name == base.db_name:
        pytest.fail("integration tests must not run against the development database")
    return Settings(env="test", db_name=name)


def alembic_config(settings: Settings) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["settings"] = settings
    cfg.attributes["skip_logging_config"] = True
    return cfg


@pytest.fixture(scope="session")
def migrator_engine(db_settings: Settings) -> Iterator[Engine]:
    engine = create_db_engine(db_settings, role="migrator")
    failure: str | None = None
    try:
        check_database(engine)
    except SQLAlchemyError as exc:
        failure = type(exc).__name__
    if failure is not None:  # outside the except block: no chained driver traceback
        engine.dispose()
        pytest.fail(
            f"PostgreSQL test database unreachable ({failure}). "
            "Run 'make env' and 'make db-up' first.",
            pytrace=False,
        )
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def migrated(db_settings: Settings, migrator_engine: Engine) -> None:
    """A freshly migrated schema per session: base -> head on the test database."""
    cfg = alembic_config(db_settings)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture
def app_engine(db_settings: Settings, migrated: None) -> Iterator[Engine]:
    engine = create_db_engine(db_settings, role="app")
    yield engine
    engine.dispose()


@pytest.fixture
def app_conn(app_engine: Engine) -> Iterator[Connection]:
    """A connection whose transaction is always rolled back."""
    with app_engine.connect() as conn:
        trans = conn.begin()
        try:
            yield conn
        finally:
            trans.rollback()


# ---------------------------------------------------------------- task 02 fixtures


def set_tenant(conn: Connection, tenant_id: UUID) -> None:
    """Transaction-local tenant for Row-Level Security (as the unit of work does)."""
    conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)})


def insert_tenant(conn: Connection, tenant: UUID) -> None:
    """Insert a tenant row inside an open transaction (sets app.tenant_id)."""
    set_tenant(conn, tenant)
    conn.execute(
        text("INSERT INTO core.tenant (id, name, created_at) VALUES (:t, 'Synthetic', :at)"),
        {"t": tenant, "at": T0},
    )


@pytest.fixture
def tenant_id(app_engine: Engine) -> UUID:
    """A fresh synthetic tenant per test; RLS isolates its committed data."""
    return create_tenant(app_engine, "Synthetic tenant", FixedClock(T0))


@pytest.fixture
def decision_uow(db_settings: Settings, app_engine: Engine) -> SqlUnitOfWork[DecisionPorts]:
    return decision_unit_of_work(db_settings, app_engine)


def seed_recommendation(
    uow: SqlUnitOfWork[DecisionPorts],
    tenant: UUID,
    *,
    expires_at: datetime | None = None,
) -> UUID:
    rid = uuid4()
    with uow.transaction(tenant) as tx:
        tx.recommendations.add_proposed(
            NewRecommendation(rid, content_hash(str(rid)), T0, expires_at or T0 + timedelta(days=1))
        )
    return rid


def count_rows(engine: Engine, tenant: UUID, table: str) -> int:
    """Count a tenant's rows in a fresh connection (sees committed data only)."""
    assert table in {"recommendation.decision", "ledger.entry", "recommendation.recommendation"}
    with engine.connect() as conn, conn.begin():
        set_tenant(conn, tenant)
        return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())


# Shared HTTP fixtures for catalog and ingestion tests.
from tests.integration.ingestion_support import (  # noqa: E402, F401
    api,
    client,
    clock,
    settings_overrides,
)
