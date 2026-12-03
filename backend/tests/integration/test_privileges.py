"""Database privilege audit: permitted and forbidden operations (ADR 0002).

Forbidden operations each run on their own connection, because a failed
statement aborts its transaction.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from alembic import command
from psycopg import errors as pg_errors
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from memreda.core.config import Settings
from tests.factories import T0, content_hash
from tests.integration.conftest import alembic_config, insert_tenant, set_tenant

APP_ROLE = "memreda_app"
MODULE_SCHEMAS = ["core", "catalog", "ingestion", "recommendation", "ledger", "forecasting"]
APPEND_ONLY = ["recommendation.decision", "ledger.entry"]


def _insert_recommendation(conn: Connection, tenant: UUID) -> UUID:
    rid = uuid4()
    conn.execute(
        text(
            "INSERT INTO recommendation.recommendation"
            " (id, tenant_id, state, version, content_sha256, created_at, updated_at)"
            " VALUES (:id, :t, 'proposed', 1, :h, :at, :at)"
        ),
        {"id": rid, "t": tenant, "h": content_hash("p"), "at": T0},
    )
    return rid


def _insert_decision(conn: Connection, tenant: UUID, rid: UUID) -> None:
    conn.execute(
        text(
            "INSERT INTO recommendation.decision (id, tenant_id, recommendation_id,"
            " recommendation_version, action, resulting_state, actor_subject, actor_kind,"
            " idempotency_key, request_sha256, decided_at) VALUES (:id, :t, :r, 1, 'approve',"
            " 'approved', 'human@synthetic.test', 'human', :k, :h, :at)"
        ),
        {"id": uuid4(), "t": tenant, "r": rid, "k": uuid4(), "h": content_hash("d"), "at": T0},
    )


def _insert_ledger(conn: Connection, tenant: UUID) -> None:
    conn.execute(
        text(
            "INSERT INTO ledger.entry (tenant_id, sequence, prev_hash, entry_hash, payload_type,"
            " subject_id, payload, recorded_at) VALUES (:t, 1, repeat('0', 64), :h,"
            " 'synthetic.v1', :s, '{}', :at)"
        ),
        {"t": tenant, "h": content_hash("e"), "s": uuid4(), "at": T0},
    )


@pytest.fixture
def seeded_conn(app_engine: Engine) -> Iterator[tuple[Connection, UUID]]:
    """App-role connection with one row in each table; always rolled back."""
    tenant = uuid4()
    with app_engine.connect() as conn:
        trans = conn.begin()
        insert_tenant(conn, tenant)
        rid = _insert_recommendation(conn, tenant)
        _insert_decision(conn, tenant, rid)
        _insert_ledger(conn, tenant)
        try:
            yield conn, tenant
        finally:
            trans.rollback()


def _assert_insufficient_privilege(conn: Connection, sql: str) -> None:
    with pytest.raises(ProgrammingError) as info:
        conn.execute(text(sql))
    assert isinstance(info.value.orig, pg_errors.InsufficientPrivilege), info.value.orig


# ---------------------------------------------------------------- permitted


def test_app_can_use_its_tables(seeded_conn: tuple[Connection, UUID]) -> None:
    conn, _ = seeded_conn
    for table in ("recommendation.recommendation", "recommendation.decision", "ledger.entry"):
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
    updated = conn.execute(
        text("UPDATE recommendation.recommendation SET state = 'approved', version = 2")
    )
    assert updated.rowcount == 1


def test_app_role_has_exactly_the_granted_table_privileges(app_conn: Connection) -> None:
    expected = {
        "recommendation.recommendation": {"SELECT", "INSERT", "UPDATE"},
        "recommendation.decision": {"SELECT", "INSERT"},
        "ledger.entry": {"SELECT", "INSERT"},
        "forecasting.forecast_run": {"SELECT", "INSERT"},
        "forecasting.forecast_series": {"SELECT", "INSERT"},
        "forecasting.forecast_point": {"SELECT", "INSERT"},
        "forecasting.forecast_window": {"SELECT", "INSERT"},
    }
    all_privileges = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
    for table, allowed in expected.items():
        held = {
            p
            for p in all_privileges
            if app_conn.execute(
                text("SELECT has_table_privilege(current_user, :t, :p)"), {"t": table, "p": p}
            ).scalar_one()
        }
        assert held == allowed, table


# ---------------------------------------------------------------- forbidden: app role


@pytest.mark.invariant("I-L3")
@pytest.mark.parametrize("table", APPEND_ONLY)
@pytest.mark.parametrize(
    "statement", ["UPDATE {t} SET tenant_id = tenant_id", "DELETE FROM {t}", "TRUNCATE {t}"]
)
def test_app_cannot_modify_append_only_tables(
    app_engine: Engine, table: str, statement: str
) -> None:
    with app_engine.connect() as conn:
        _assert_insufficient_privilege(conn, statement.format(t=table))


@pytest.mark.parametrize("statement", ["DELETE FROM {t}", "TRUNCATE {t}"])
def test_app_cannot_delete_recommendations(app_engine: Engine, statement: str) -> None:
    with app_engine.connect() as conn:
        _assert_insufficient_privilege(conn, statement.format(t="recommendation.recommendation"))


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE SCHEMA rogue",
        "CREATE TEMP TABLE rogue (id int)",
        "SET ROLE memreda_migrator",
        "ALTER TABLE ledger.entry ADD COLUMN rogue int",
        "DROP TABLE ledger.entry",
        "SELECT * FROM public.alembic_version",
        "CREATE TABLE public.rogue (id int)",
        "CREATE INDEX rogue ON ledger.entry (payload_type)",
        "ALTER TABLE recommendation.recommendation DISABLE ROW LEVEL SECURITY",
    ],
)
def test_app_cannot_run_ddl_or_escalate(app_engine: Engine, sql: str) -> None:
    with app_engine.connect() as conn:
        _assert_insufficient_privilege(conn, sql)


def test_app_cannot_assume_migrator_privileges(app_conn: Connection, db_settings: Settings) -> None:
    row = app_conn.execute(
        text(
            "SELECT pg_has_role(current_user, :m, 'MEMBER') AS member,"
            " pg_has_role(current_user, :m, 'USAGE') AS usage,"
            " has_database_privilege(current_user, current_database(), 'CREATE') AS db_create,"
            " has_database_privilege(current_user, current_database(), 'TEMP') AS db_temp,"
            " (SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member"
            "  WHERE r.rolname = current_user) AS memberships"
        ),
        {"m": db_settings.db_migrator_user},
    ).one()
    assert row.member is False
    assert row.usage is False
    assert row.db_create is False
    assert row.db_temp is False
    assert row.memberships == 0


# ---------------------------------------------------------------- migrator role


def test_migrator_owns_every_module_object_and_is_not_superuser(
    migrator_engine: Engine, db_settings: Settings
) -> None:
    with migrator_engine.connect() as conn:
        owners = set(
            conn.execute(
                text(
                    "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ANY(:s)"
                ),
                {"s": MODULE_SCHEMAS},
            ).scalars()
        )
        is_super = conn.execute(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ).scalar_one()
    assert owners == {db_settings.db_migrator_user}
    assert is_super is False


@pytest.mark.invariant("I-L3")
@pytest.mark.parametrize("table", APPEND_ONLY)
@pytest.mark.parametrize(
    "statement", ["UPDATE {t} SET tenant_id = tenant_id", "DELETE FROM {t}", "TRUNCATE {t}"]
)
def test_append_only_trigger_blocks_even_the_table_owner(
    migrator_engine: Engine, table: str, statement: str
) -> None:
    tenant = uuid4()
    with migrator_engine.connect() as conn:
        trans = conn.begin()
        try:
            insert_tenant(conn, tenant)
            rid = _insert_recommendation(conn, tenant)
            _insert_decision(conn, tenant, rid)
            _insert_ledger(conn, tenant)
            with pytest.raises(DBAPIError, match="append-only"):
                conn.execute(text(statement.format(t=table)))
        finally:
            trans.rollback()


def test_migrations_refuse_to_run_as_the_app_role(db_settings: Settings) -> None:
    """env.py checks it is connected as the database-owning migrator."""
    as_app = Settings(
        env="test",
        db_name=db_settings.db_name,
        db_app_user="unused_role",
        db_migrator_user=db_settings.db_app_user,
        db_migrator_password=db_settings.db_app_password,
    )
    with pytest.raises(RuntimeError, match="migrations must run as the database owner"):
        command.upgrade(alembic_config(as_app), "head")


# ---------------------------------------------------------------- default privileges


def test_default_privileges_are_configured_for_every_module_schema(
    migrator_engine: Engine, db_settings: Settings
) -> None:
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT n.nspname, d.defaclobjtype, pg_get_userbyid(d.defaclrole) AS owner,"
                " d.defaclacl::text AS acl FROM pg_default_acl d"
                " JOIN pg_namespace n ON n.oid = d.defaclnamespace"
            )
        ).all()
    by_key = {(r.nspname, r.defaclobjtype): r for r in rows}
    for schema in MODULE_SCHEMAS:
        tables, sequences = by_key[(schema, "r")], by_key[(schema, "S")]
        assert tables.owner == sequences.owner == db_settings.db_migrator_user
        assert f"{APP_ROLE}=r/" in tables.acl  # SELECT only
        assert f"{APP_ROLE}=rU/" in sequences.acl  # SELECT, USAGE


@pytest.mark.parametrize("schema", MODULE_SCHEMAS)
def test_new_objects_receive_read_only_app_privileges(migrator_engine: Engine, schema: str) -> None:
    with migrator_engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text(f"CREATE TABLE {schema}.probe_table (id int)"))
            conn.execute(text(f"CREATE SEQUENCE {schema}.probe_seq"))

            def has(fn: str, obj: str, priv: str) -> bool:
                return bool(
                    conn.execute(
                        text(f"SELECT {fn}(:r, :o, :p)"), {"r": APP_ROLE, "o": obj, "p": priv}
                    ).scalar_one()
                )

            table, seq = f"{schema}.probe_table", f"{schema}.probe_seq"
            assert has("has_table_privilege", table, "SELECT")
            for priv in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert not has("has_table_privilege", table, priv), priv
            assert has("has_sequence_privilege", seq, "USAGE")
            assert has("has_sequence_privilege", seq, "SELECT")
            assert not has("has_sequence_privilege", seq, "UPDATE")
        finally:
            trans.rollback()


# ---------------------------------------------------------------- row-level security


def test_rls_hides_other_tenants_rows(app_engine: Engine) -> None:
    tenant_a, tenant_b = uuid4(), uuid4()
    with app_engine.connect() as conn:
        trans = conn.begin()
        try:
            insert_tenant(conn, tenant_a)
            _insert_recommendation(conn, tenant_a)
            count = "SELECT count(*) FROM recommendation.recommendation"
            assert conn.execute(text(count)).scalar_one() == 1
            set_tenant(conn, tenant_b)
            assert conn.execute(text(count)).scalar_one() == 0
            conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
            assert conn.execute(text(count)).scalar_one() == 0
        finally:
            trans.rollback()


def test_rls_rejects_writes_for_another_tenant(app_engine: Engine) -> None:
    with app_engine.connect() as conn:
        set_tenant(conn, uuid4())
        with pytest.raises(ProgrammingError, match="row-level security"):
            _insert_recommendation(conn, uuid4())


def test_rls_without_tenant_setting_rejects_writes(app_engine: Engine) -> None:
    with app_engine.connect() as conn, pytest.raises(ProgrammingError, match="row-level security"):
        _insert_recommendation(conn, uuid4())
