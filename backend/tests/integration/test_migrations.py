"""Migrations upgrade to head, downgrade to base, and upgrade again cleanly."""

from __future__ import annotations

from typing import Any
from uuid import UUID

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


def test_downgrading_0008_and_upgrading_again_keeps_stored_runs_intact(
    db_settings: Settings, app_engine: Engine, migrated: None, api: Any
) -> None:
    """A downgrade must not destroy stored forecast evidence: a run with a series refused at
    gate G0 (no input hash) survives 0008 -> 0007 -> 0008 with its request and content hashes."""
    from memreda.forecasting.persistence.repository import SqlForecastRunRepository
    from tests.fixtures.synthetic.forecast_records import NOT_EVALUATED, chain, run, series
    from tests.integration.conftest import set_tenant

    store, product = UUID(api.store()), UUID(api.product("SKU-G0"))
    g0 = series(product, produced=False, reason_code="unsupported_input",
                fallback=chain(*((m, NOT_EVALUATED, ("gate:unsupported_input",))
                                 for m in ("tsb_empirical", "historical_mean"))),
                input_sha256=None, data_summary=None, exposure=None, series_class=None)  # fmt: skip
    record = run(store, (g0,))
    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        SqlForecastRunRepository(conn, api.tenant_id).insert_run(record)
    cfg = alembic_config(db_settings)
    command.downgrade(cfg, "0007")
    command.upgrade(cfg, "head")
    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        assert SqlForecastRunRepository(conn, api.tenant_id).get_run(record.id) == record
