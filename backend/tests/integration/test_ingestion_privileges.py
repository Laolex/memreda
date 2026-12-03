"""Privileges, append-only enforcement and tenant isolation for catalog and ingestion."""

from __future__ import annotations

from uuid import UUID

import pytest
from psycopg import errors as pg_errors
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from memreda.core.clock import FixedClock
from memreda.core.tenants import create_tenant
from tests.factories import T0
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    INVENTORY_HEADER,
    csv_bytes,
    daily_profile,
    inventory_profile,
)
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api

INSERT_ONLY = [
    "core.tenant",
    "catalog.store",
    "catalog.product",
    "catalog.unit_conversion",
    "catalog.product_alias",
    "catalog.supplier",
    "catalog.supplier_product_terms",
    "ingestion.source_file",
    "ingestion.mapping_profile",
    "ingestion.raw_row",
    "ingestion.validation_run",
    "ingestion.row_issue",
    "ingestion.sales_observation",
    "ingestion.inventory_snapshot",
    "ingestion.coverage_record",
    "ingestion.batch_retraction",
]
APPEND_ONLY_TRIGGERED = [t for t in INSERT_ONLY if t.startswith("ingestion.")]
TENANT_TABLES = [t for t in INSERT_ONLY if t != "core.tenant"] + ["ingestion.import_batch"]
PRIVILEGES = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]


@pytest.fixture
def committed(api: Api) -> dict[str, str]:
    """One committed synthetic batch with coverage, so every ingestion table has rows."""
    store = api.store()
    api.product("MILK-400G")
    profile = api.profile(daily_profile())
    batch = api.upload(
        store,
        profile,
        csv_bytes(
            DAILY_HEADER,
            [("01/02/2026", "MILK-400G", "2", "", ""), ("02/02/2026", "UNKNOWN", "1", "", "")],
        ),
    )
    api.validate(batch["id"])
    api.commit(batch["id"], accept_partial=True, coverage=("2026-02-01", "2026-02-01"))
    api.ingest(
        store,
        api.profile(inventory_profile(), "stock"),
        csv_bytes(INVENTORY_HEADER, [("2026-02-01", "MILK-400G", "0")]),
    )
    withdrawn = api.ingest(
        store, profile, csv_bytes(DAILY_HEADER, [("05/02/2026", "MILK-400G", "1", "", "")])
    )
    api.post(
        f"/api/v1/import-batches/{withdrawn['batch']['id']}/retract",
        {"reason": "Synthetic retraction"},
        expect=200,
    )
    return {"store": store, "batch": batch["id"]}


def _held(conn: Connection, table: str) -> set[str]:
    return {
        p
        for p in PRIVILEGES
        if conn.execute(
            text("SELECT has_table_privilege(current_user, :t, :p)"), {"t": table, "p": p}
        ).scalar_one()
    }


@pytest.mark.parametrize("table", INSERT_ONLY)
def test_app_role_may_only_read_and_insert(app_conn: Connection, table: str) -> None:
    assert _held(app_conn, table) == {"SELECT", "INSERT"}


def test_import_batch_is_the_only_mutable_ingestion_table(app_conn: Connection) -> None:
    assert _held(app_conn, "ingestion.import_batch") == {"SELECT", "INSERT", "UPDATE"}


@pytest.mark.invariant("I-D1")
@pytest.mark.invariant("I-D2")
@pytest.mark.parametrize("table", APPEND_ONLY_TRIGGERED)
def test_append_only_trigger_blocks_even_the_owner(
    committed: dict[str, str], migrator_engine: Engine, table: str
) -> None:
    for statement in (f"UPDATE {table} SET tenant_id = tenant_id", f"DELETE FROM {table}"):
        with migrator_engine.connect() as conn, conn.begin():
            exists = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            assert exists > 0, table
            with pytest.raises(DBAPIError, match="append-only"):
                conn.execute(text(statement))


@pytest.mark.parametrize(
    ("assignment", "message"),
    [
        ("state = 'validated'", "invalid import_batch transition"),
        ("committed_at = committed_at + interval '1 second'", "committed_at is immutable"),
        ("store_id = gen_random_uuid()", "identity columns are immutable"),
        ("latest_run = 0", "latest_run cannot decrease"),
    ],
)
def test_batch_guard_trigger_protects_knowledge_time_and_identity(
    committed: dict[str, str], migrator_engine: Engine, assignment: str, message: str
) -> None:
    with (
        migrator_engine.connect() as conn,
        conn.begin(),
        pytest.raises(DBAPIError, match=message),
    ):
        conn.execute(
            text(f"UPDATE ingestion.import_batch SET {assignment} WHERE id = :b"),
            {"b": committed["batch"]},
        )


def test_batches_cannot_be_deleted(committed: dict[str, str], migrator_engine: Engine) -> None:
    with (
        migrator_engine.connect() as conn,
        conn.begin(),
        pytest.raises(DBAPIError, match="append-only"),
    ):
        conn.execute(text("DELETE FROM ingestion.import_batch"))


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_rls_isolates_every_catalog_and_ingestion_table(
    committed: dict[str, str], api: Api, app_engine: Engine, table: str
) -> None:
    other = create_tenant(app_engine, "Other synthetic tenant", FixedClock(T0))
    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        mine = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
        set_tenant(conn, other)
        theirs = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
        conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
        unset = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
    if table not in (
        "catalog.unit_conversion",
        "catalog.supplier",
        "catalog.product_alias",
        "catalog.supplier_product_terms",
    ):
        assert mine > 0, table
    assert (theirs, unset) == (0, 0)


def test_other_tenant_gets_404_for_batches_observations_and_stores(
    committed: dict[str, str], api: Api, app_engine: Engine
) -> None:
    other = Api(api.client, api.clock, create_tenant(app_engine, "Other", FixedClock(T0)))
    assert other.get(f"/api/v1/import-batches/{committed['batch']}", expect=404)["code"] == (
        "import_batch_not_found"
    )
    assert other.post(
        f"/api/v1/import-batches/{committed['batch']}/retract", {"reason": "x"}, expect=404
    )
    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        obs: UUID = conn.execute(
            text("SELECT id FROM ingestion.sales_observation LIMIT 1")
        ).scalar_one()
    assert other.get(f"/api/v1/observations/{obs}/trace", expect=404)
    assert other.get(
        "/api/v1/daily-sales",
        expect=404,
        params={
            "store_id": committed["store"],
            "product_id": [str(obs)],
            "from": "2026-02-01",
            "to": "2026-02-01",
        },
    )


def test_app_cannot_bypass_the_service_to_rewrite_observations(
    committed: dict[str, str], api: Api, app_engine: Engine
) -> None:
    with app_engine.connect() as conn:
        set_tenant(conn, api.tenant_id)
        with pytest.raises(ProgrammingError) as info:
            conn.execute(text("UPDATE ingestion.sales_observation SET quantity_base_qty = 0"))
        assert isinstance(info.value.orig, pg_errors.InsufficientPrivilege)


@pytest.mark.invariant("I-D6")
def test_ingestion_tables_cannot_hold_estimated_values(
    committed: dict[str, str], api: Api, app_engine: Engine
) -> None:
    """value_kind is fixed to 'observed' by CHECK constraints in the ingestion schema."""
    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        kinds = conn.execute(
            text(
                "SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint"
                " WHERE contype = 'c' AND pg_get_constraintdef(oid) LIKE '%value_kind%'"
                " AND connamespace = 'ingestion'::regnamespace"
            )
        ).all()
    assert {k[0] for k in kinds} == {"ingestion.sales_observation", "ingestion.inventory_snapshot"}
    assert all("'observed'" in k[1] and "estimated" not in k[1] for k in kinds)
    # and estimates live elsewhere (I-D6): the forecasting schema fixes value_kind to estimated
    with app_engine.connect() as conn, conn.begin():
        elsewhere = (
            conn.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE contype = 'c'"
                    " AND connamespace = 'forecasting'::regnamespace"
                    " AND pg_get_constraintdef(oid) LIKE '%value_kind%'"
                )
            )
            .scalars()
            .all()
        )
    assert elsewhere
    assert all("'estimated'" in c and "observed" not in c for c in elsewhere)
