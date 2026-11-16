"""Default privileges; recommendation and ledger schemas for the approval boundary.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-16

Privilege model (ADR 0002):
* Default privileges for objects the migrator creates in module schemas:
  tables -> SELECT only; sequences -> USAGE, SELECT. Write privileges are
  never defaulted: each table grants exactly what the app needs, so insert-only
  tables cannot accidentally receive UPDATE or DELETE.
* Row-Level Security on every tenant table, keyed on the transaction-local
  setting ``app.tenant_id``. If it is unset, no rows are visible or writable.
* ``recommendation.decision`` and ``ledger.entry`` are append-only: the app
  role has SELECT and INSERT only, and a trigger rejects UPDATE, DELETE and
  TRUNCATE for every role, including the table owner.
"""

from collections.abc import Sequence

from alembic import context, op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXISTING_SCHEMAS = ("core", "catalog", "ingestion")
NEW_SCHEMAS = ("recommendation", "ledger")
TENANT_PREDICATE = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def _app_role() -> str:
    role = context.config.attributes["app_role"]
    return op.get_bind().dialect.identifier_preparer.quote(role)


def _default_privileges(schema: str, app: str) -> None:
    # Applies to objects later created by the current (migrator) role.
    # schema is a module constant; app is quoted by the dialect's identifier preparer.
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} GRANT SELECT ON TABLES TO {app}")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} GRANT USAGE, SELECT ON SEQUENCES TO {app}"
    )


def _revoke_default_privileges(schema: str, app: str) -> None:
    # schema is a module constant; app is quoted by the dialect's identifier preparer.
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE SELECT ON TABLES FROM {app}")  # noqa: S608
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE USAGE, SELECT ON SEQUENCES FROM {app}"  # noqa: S608
    )


def _tenant_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
    )


def _append_only(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER append_only_row BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION core.reject_mutation()"
    )
    op.execute(
        f"CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION core.reject_mutation()"
    )


def upgrade() -> None:
    app = _app_role()

    for schema in NEW_SCHEMAS:
        op.execute(f"CREATE SCHEMA {schema}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM PUBLIC")
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {app}")
    for schema in EXISTING_SCHEMAS + NEW_SCHEMAS:
        _default_privileges(schema, app)

    op.execute(
        """
        CREATE FUNCTION core.reject_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'table %.% is append-only', TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION core.reject_mutation() FROM PUBLIC")

    op.execute(
        """
        CREATE TABLE recommendation.recommendation (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            state text NOT NULL CHECK (state IN
                ('proposed', 'approved', 'rejected', 'modified_and_approved', 'expired')),
            version integer NOT NULL CHECK (version >= 1),
            content_sha256 char(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL,
            expires_at timestamptz,
            updated_at timestamptz NOT NULL,
            CONSTRAINT uq_recommendation_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE recommendation.decision (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            recommendation_id uuid NOT NULL,
            recommendation_version integer NOT NULL CHECK (recommendation_version >= 1),
            action text NOT NULL CHECK (action IN ('approve', 'reject')),
            resulting_state text NOT NULL CHECK (resulting_state IN ('approved', 'rejected')),
            actor_subject text NOT NULL CHECK (length(actor_subject) > 0),
            actor_kind text NOT NULL CHECK (actor_kind = 'human'),
            reason text CHECK (reason IS NULL OR length(reason) <= 2000),
            idempotency_key uuid NOT NULL,
            request_sha256 char(64) NOT NULL,
            decided_at timestamptz NOT NULL,
            CONSTRAINT uq_decision_recommendation_id UNIQUE (recommendation_id),
            CONSTRAINT uq_decision_tenant_id_idempotency_key UNIQUE (tenant_id, idempotency_key),
            CONSTRAINT fk_decision_recommendation FOREIGN KEY (tenant_id, recommendation_id)
                REFERENCES recommendation.recommendation (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE ledger.entry (
            tenant_id uuid NOT NULL,
            sequence bigint NOT NULL CHECK (sequence >= 1),
            prev_hash char(64) NOT NULL CHECK (prev_hash ~ '^[0-9a-f]{64}$'),
            entry_hash char(64) NOT NULL CHECK (entry_hash ~ '^[0-9a-f]{64}$'),
            payload_type text NOT NULL CHECK (length(payload_type) > 0),
            subject_id uuid NOT NULL,
            payload text NOT NULL,
            recorded_at timestamptz NOT NULL,
            CONSTRAINT pk_entry PRIMARY KEY (tenant_id, sequence),
            CONSTRAINT uq_entry_tenant_id_entry_hash UNIQUE (tenant_id, entry_hash),
            CONSTRAINT uq_entry_tenant_id_payload_type_subject_id
                UNIQUE (tenant_id, payload_type, subject_id),
            CONSTRAINT ck_entry_genesis CHECK ((sequence = 1) = (prev_hash = repeat('0', 64)))
        )
        """
    )

    # Explicit write privileges (SELECT comes from the default privileges above).
    op.execute(f"GRANT INSERT, UPDATE ON recommendation.recommendation TO {app}")
    op.execute(f"GRANT INSERT ON recommendation.decision TO {app}")
    op.execute(f"GRANT INSERT ON ledger.entry TO {app}")

    for table in ("recommendation.recommendation", "recommendation.decision", "ledger.entry"):
        _tenant_rls(table)
    _append_only("recommendation.decision")
    _append_only("ledger.entry")


def downgrade() -> None:
    app = _app_role()
    op.execute("DROP TABLE ledger.entry")
    op.execute("DROP TABLE recommendation.decision")
    op.execute("DROP TABLE recommendation.recommendation")
    op.execute("DROP FUNCTION core.reject_mutation()")
    for schema in EXISTING_SCHEMAS + NEW_SCHEMAS:
        _revoke_default_privileges(schema, app)
    for schema in reversed(NEW_SCHEMAS):
        op.execute(f"DROP SCHEMA {schema} RESTRICT")
