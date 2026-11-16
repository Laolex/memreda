"""Integration fixtures: a real PostgreSQL 16 test database (never SQLite).

Uses database ``<MEMREDA_DB_NAME>_test`` (override with MEMREDA_TEST_DB_NAME),
created by docker/postgres/initdb. Migrations run once per session as the
migrator role; tests connect as the application role.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from memreda.core.config import Settings
from memreda.core.db import check_database, create_db_engine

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
    command.upgrade(alembic_config(db_settings), "head")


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
