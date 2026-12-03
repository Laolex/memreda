"""Migrations upgrade to head, downgrade to base, and upgrade again cleanly."""

from __future__ import annotations

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text

from memreda.core.config import Settings
from tests.integration.conftest import BACKEND, alembic_config

MODULE_SCHEMAS = {"core", "catalog", "ingestion", "recommendation", "ledger", "forecasting"}


def _schemas(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT nspname FROM pg_namespace")).scalars()
        return set(rows) & MODULE_SCHEMAS


def _current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar()
        if exists is None:
            return None
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_single_linear_history() -> None:
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    assert len(script.get_heads()) == 1


def test_upgrade_downgrade_upgrade(
    db_settings: Settings, migrator_engine: Engine, migrated: None
) -> None:
    cfg = alembic_config(db_settings)
    head = ScriptDirectory.from_config(cfg).get_current_head()

    assert _current_revision(migrator_engine) == head
    assert _schemas(migrator_engine) == MODULE_SCHEMAS

    command.downgrade(cfg, "base")
    assert _current_revision(migrator_engine) is None
    assert _schemas(migrator_engine) == set()

    command.upgrade(cfg, "head")
    assert _current_revision(migrator_engine) == head
    assert _schemas(migrator_engine) == MODULE_SCHEMAS
