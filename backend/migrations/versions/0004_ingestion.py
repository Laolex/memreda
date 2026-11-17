"""Ingestion tables: source files, profiles, batches, raw rows, issues, observations.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-17

Everything except ``import_batch`` is insert-only for the app role (SELECT by
default privileges, INSERT granted here) and protected by the append-only
trigger. ``import_batch`` holds mutable workflow state; a trigger allows only
the documented state transitions and freezes identity columns and
``committed_at`` (the knowledge time) once set. ADR 0004.
"""

from collections.abc import Sequence

from alembic import context, op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_PREDICATE = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
HEX64 = "~ '^[0-9a-f]{64}$'"
INSERT_ONLY = (
    "ingestion.source_file",
    "ingestion.mapping_profile",
    "ingestion.raw_row",
    "ingestion.validation_run",
    "ingestion.row_issue",
    "ingestion.sales_observation",
    "ingestion.inventory_snapshot",
    "ingestion.coverage_record",
    "ingestion.batch_retraction",
)
ALL_TABLES = (
    "ingestion.source_file",
    "ingestion.mapping_profile",
    "ingestion.import_batch",
    *INSERT_ONLY[2:],
)


def _app_role() -> str:
    role = context.config.attributes["app_role"]
    return op.get_bind().dialect.identifier_preparer.quote(role)


def upgrade() -> None:
    app = _app_role()
    op.execute(
        f"""
        CREATE TABLE ingestion.source_file (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            content_sha256 char(64) NOT NULL CHECK (content_sha256 {HEX64}),
            byte_size bigint NOT NULL CHECK (byte_size > 0),
            storage_key text NOT NULL,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL,
            CONSTRAINT uq_source_file_tenant_id_content_sha256 UNIQUE (tenant_id, content_sha256),
            CONSTRAINT uq_source_file_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE ingestion.mapping_profile (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
            version integer NOT NULL CHECK (version >= 1),
            dataset_kind text NOT NULL
                CHECK (dataset_kind IN ('sales_daily', 'sales_lines', 'inventory_snapshot')),
            spec jsonb NOT NULL,
            spec_sha256 char(64) NOT NULL CHECK (spec_sha256 {HEX64}),
            created_by text NOT NULL,
            created_at timestamptz NOT NULL,
            CONSTRAINT uq_mapping_profile_version UNIQUE (tenant_id, name, version),
            CONSTRAINT uq_mapping_profile_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE ingestion.import_batch (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            store_id uuid NOT NULL,
            source_file_id uuid NOT NULL,
            profile_id uuid NOT NULL,
            dataset_kind text NOT NULL
                CHECK (dataset_kind IN ('sales_daily', 'sales_lines', 'inventory_snapshot')),
            original_filename text CHECK (length(original_filename) <= 255),
            media_type text NOT NULL,
            state text NOT NULL CHECK (state IN
                ('uploaded', 'validated', 'committed', 'rejected', 'retracted', 'failed')),
            latest_run integer NOT NULL DEFAULT 0 CHECK (latest_run >= 0),
            failure_code text,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            committed_at timestamptz,
            committed_by text,
            CONSTRAINT ck_import_batch_committed
                CHECK ((state IN ('committed', 'retracted')) = (committed_at IS NOT NULL)),
            CONSTRAINT uq_import_batch_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_import_batch_tenant_id_id_store_id UNIQUE (tenant_id, id, store_id),
            CONSTRAINT fk_import_batch_store FOREIGN KEY (tenant_id, store_id)
                REFERENCES catalog.store (tenant_id, id),
            CONSTRAINT fk_import_batch_source_file FOREIGN KEY (tenant_id, source_file_id)
                REFERENCES ingestion.source_file (tenant_id, id),
            CONSTRAINT fk_import_batch_profile FOREIGN KEY (tenant_id, profile_id)
                REFERENCES ingestion.mapping_profile (tenant_id, id)
        )
        """
    )
    # Invariant I-D7: one live batch per (tenant, store, file bytes, profile version).
    op.execute(
        "CREATE UNIQUE INDEX uq_import_batch_live ON ingestion.import_batch "
        "(tenant_id, store_id, source_file_id, profile_id) "
        "WHERE state IN ('uploaded', 'validated', 'committed')"
    )
    op.execute(
        "CREATE INDEX ix_import_batch_store_state ON ingestion.import_batch "
        "(tenant_id, store_id, state)"
    )
    op.execute(
        """
        CREATE FUNCTION ingestion.guard_batch_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id
               OR NEW.store_id <> OLD.store_id OR NEW.source_file_id <> OLD.source_file_id
               OR NEW.profile_id <> OLD.profile_id OR NEW.dataset_kind <> OLD.dataset_kind
               OR NEW.created_at <> OLD.created_at OR NEW.created_by <> OLD.created_by
               OR NEW.media_type <> OLD.media_type
               OR NEW.original_filename IS DISTINCT FROM OLD.original_filename THEN
                RAISE EXCEPTION 'import_batch identity columns are immutable'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.committed_at IS NOT NULL AND (
                   NEW.committed_at IS DISTINCT FROM OLD.committed_at
                   OR NEW.committed_by IS DISTINCT FROM OLD.committed_by) THEN
                RAISE EXCEPTION 'import_batch committed_at is immutable once set'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.latest_run < OLD.latest_run THEN
                RAISE EXCEPTION 'import_batch latest_run cannot decrease'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NOT (OLD.state, NEW.state) IN (
                ('uploaded', 'validated'), ('uploaded', 'failed'), ('uploaded', 'rejected'),
                ('validated', 'validated'), ('validated', 'committed'),
                ('validated', 'rejected'), ('validated', 'failed'),
                ('committed', 'retracted')) THEN
                RAISE EXCEPTION 'invalid import_batch transition % -> %', OLD.state, NEW.state
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION ingestion.guard_batch_update() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER guard_batch_update BEFORE UPDATE ON ingestion.import_batch "
        "FOR EACH ROW EXECUTE FUNCTION ingestion.guard_batch_update()"
    )
    op.execute(
        "CREATE TRIGGER no_delete BEFORE DELETE ON ingestion.import_batch "
        "FOR EACH ROW EXECUTE FUNCTION core.reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER no_truncate BEFORE TRUNCATE ON ingestion.import_batch "
        "FOR EACH STATEMENT EXECUTE FUNCTION core.reject_mutation()"
    )

    op.execute(
        """
        CREATE TABLE ingestion.raw_row (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            batch_id uuid NOT NULL,
            line_number integer NOT NULL CHECK (line_number >= 1),
            cells text[] NOT NULL,
            CONSTRAINT uq_raw_row_batch_id_line_number UNIQUE (batch_id, line_number),
            CONSTRAINT uq_raw_row_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_raw_row_batch FOREIGN KEY (tenant_id, batch_id)
                REFERENCES ingestion.import_batch (tenant_id, id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE ingestion.validation_run (
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            batch_id uuid NOT NULL,
            run_number integer NOT NULL CHECK (run_number >= 1),
            outcome text NOT NULL CHECK (outcome IN ('validated', 'failed')),
            rows_total integer NOT NULL CHECK (rows_total >= 0),
            rows_accepted integer NOT NULL CHECK (rows_accepted >= 0),
            rows_rejected integer NOT NULL CHECK (rows_rejected >= 0),
            rows_with_warnings integer NOT NULL CHECK (rows_with_warnings >= 0),
            result_sha256 char(64) CHECK (result_sha256 {HEX64}),
            profile jsonb NOT NULL,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL,
            CONSTRAINT pk_validation_run PRIMARY KEY (batch_id, run_number),
            CONSTRAINT ck_validation_run_counts
                CHECK (rows_accepted + rows_rejected = rows_total),
            CONSTRAINT fk_validation_run_batch FOREIGN KEY (tenant_id, batch_id)
                REFERENCES ingestion.import_batch (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE ingestion.row_issue (
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            batch_id uuid NOT NULL,
            run_number integer NOT NULL,
            ordinal integer NOT NULL CHECK (ordinal >= 1),
            line_number integer,
            column_name text,
            code text NOT NULL,
            severity text NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
            raw_value text,
            message text NOT NULL,
            details jsonb NOT NULL DEFAULT '{}',
            CONSTRAINT pk_row_issue PRIMARY KEY (batch_id, run_number, ordinal),
            CONSTRAINT fk_row_issue_run FOREIGN KEY (batch_id, run_number)
                REFERENCES ingestion.validation_run (batch_id, run_number)
                DEFERRABLE INITIALLY DEFERRED
        )
        """
    )
    op.execute("CREATE INDEX ix_row_issue_code ON ingestion.row_issue (batch_id, run_number, code)")
    op.execute(
        """
        CREATE TABLE ingestion.sales_observation (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            store_id uuid NOT NULL,
            product_id uuid NOT NULL,
            batch_id uuid NOT NULL,
            raw_row_id uuid NOT NULL,
            business_date date NOT NULL,
            granularity text NOT NULL CHECK (granularity IN ('daily', 'line')),
            sold_at timestamptz,
            line_id text,
            source_quantity numeric(24, 6) NOT NULL CHECK (source_quantity >= 0),
            source_unit text,
            quantity_base_qty numeric(24, 6) NOT NULL CHECK (quantity_base_qty >= 0),
            revenue_minor bigint CHECK (revenue_minor >= 0),
            unit_price_minor bigint CHECK (unit_price_minor >= 0),
            currency char(3) NOT NULL CHECK (currency = 'NGN'),
            value_kind text NOT NULL DEFAULT 'observed' CHECK (value_kind = 'observed'),
            recorded_at timestamptz NOT NULL,
            CONSTRAINT uq_sales_observation_raw_row_id UNIQUE (raw_row_id),
            CONSTRAINT ck_sales_observation_line
                CHECK ((granularity = 'line') = (sold_at IS NOT NULL)
                       AND (line_id IS NULL OR granularity = 'line')),
            CONSTRAINT fk_sales_observation_batch FOREIGN KEY (tenant_id, batch_id, store_id)
                REFERENCES ingestion.import_batch (tenant_id, id, store_id),
            CONSTRAINT fk_sales_observation_product FOREIGN KEY (tenant_id, product_id)
                REFERENCES catalog.product (tenant_id, id),
            CONSTRAINT fk_sales_observation_raw_row FOREIGN KEY (tenant_id, raw_row_id)
                REFERENCES ingestion.raw_row (tenant_id, id)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_sales_observation_lookup ON ingestion.sales_observation "
        "(tenant_id, store_id, business_date, product_id)"
    )
    op.execute("CREATE INDEX ix_sales_observation_batch ON ingestion.sales_observation (batch_id)")
    op.execute(
        """
        CREATE TABLE ingestion.inventory_snapshot (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            store_id uuid NOT NULL,
            product_id uuid NOT NULL,
            batch_id uuid NOT NULL,
            raw_row_id uuid NOT NULL,
            observed_at timestamptz NOT NULL,
            business_date date NOT NULL,
            source_quantity numeric(24, 6) NOT NULL CHECK (source_quantity >= 0),
            source_unit text,
            on_hand_base_qty numeric(24, 6) NOT NULL CHECK (on_hand_base_qty >= 0),
            value_kind text NOT NULL DEFAULT 'observed' CHECK (value_kind = 'observed'),
            recorded_at timestamptz NOT NULL,
            CONSTRAINT uq_inventory_snapshot_raw_row_id UNIQUE (raw_row_id),
            CONSTRAINT fk_inventory_snapshot_batch FOREIGN KEY (tenant_id, batch_id, store_id)
                REFERENCES ingestion.import_batch (tenant_id, id, store_id),
            CONSTRAINT fk_inventory_snapshot_product FOREIGN KEY (tenant_id, product_id)
                REFERENCES catalog.product (tenant_id, id),
            CONSTRAINT fk_inventory_snapshot_raw_row FOREIGN KEY (tenant_id, raw_row_id)
                REFERENCES ingestion.raw_row (tenant_id, id)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_inventory_snapshot_lookup ON ingestion.inventory_snapshot "
        "(tenant_id, store_id, business_date, product_id)"
    )
    op.execute(
        """
        CREATE TABLE ingestion.coverage_record (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            store_id uuid NOT NULL,
            batch_id uuid NOT NULL,
            scope text NOT NULL CHECK (scope = 'all_products'),
            start_date date NOT NULL,
            end_date date NOT NULL,
            recorded_at timestamptz NOT NULL,
            CONSTRAINT ck_coverage_record_range CHECK (start_date <= end_date),
            CONSTRAINT uq_coverage_record_batch_id UNIQUE (batch_id),
            CONSTRAINT fk_coverage_record_batch FOREIGN KEY (tenant_id, batch_id, store_id)
                REFERENCES ingestion.import_batch (tenant_id, id, store_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE ingestion.batch_retraction (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            batch_id uuid NOT NULL,
            reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 2000),
            retracted_by text NOT NULL,
            recorded_at timestamptz NOT NULL,
            CONSTRAINT uq_batch_retraction_batch_id UNIQUE (batch_id),
            CONSTRAINT fk_batch_retraction_batch FOREIGN KEY (tenant_id, batch_id)
                REFERENCES ingestion.import_batch (tenant_id, id)
        )
        """
    )

    for table in ALL_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
        )
    op.execute(f"GRANT INSERT, UPDATE ON ingestion.import_batch TO {app}")
    for table in INSERT_ONLY:
        op.execute(f"GRANT INSERT ON {table} TO {app}")
        op.execute(
            f"CREATE TRIGGER append_only_row BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION core.reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION core.reject_mutation()"
        )


def downgrade() -> None:
    for table in reversed(ALL_TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION ingestion.guard_batch_update()")
