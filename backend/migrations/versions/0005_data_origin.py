"""Label demonstration data: tenant data origin and batch origin.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-18

* ``core.tenant.data_origin``: ``live`` (a real retailer) or ``demonstration`` (a tenant
  created by ``python -m memreda.admin seed-demo``, which holds synthetic data only).
  The application role has no UPDATE on ``core.tenant``, so the label cannot be changed
  through the application.
* ``ingestion.import_batch.origin``: ``upload`` (a person uploaded the file) or ``seed``
  (the demo seeder created it). A trigger allows ``seed`` only in a demonstration tenant,
  so seeded batches can never appear in a live tenant, and ``origin`` is immutable.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUARD_BODY = """
        BEGIN
            IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id
               OR NEW.store_id <> OLD.store_id OR NEW.source_file_id <> OLD.source_file_id
               OR NEW.profile_id <> OLD.profile_id OR NEW.dataset_kind <> OLD.dataset_kind
               OR NEW.created_at <> OLD.created_at OR NEW.created_by <> OLD.created_by
               OR NEW.media_type <> OLD.media_type
               __ORIGIN__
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
"""


def _guard(with_origin: bool) -> str:
    extra = "OR NEW.origin <> OLD.origin" if with_origin else ""
    body = GUARD_BODY.replace("__ORIGIN__", extra)
    return (
        "CREATE OR REPLACE FUNCTION ingestion.guard_batch_update() RETURNS trigger "
        "LANGUAGE plpgsql AS $$" + body + "$$"
    )


def upgrade() -> None:
    op.execute(
        "ALTER TABLE core.tenant ADD COLUMN data_origin text NOT NULL DEFAULT 'live' "
        "CONSTRAINT ck_tenant_data_origin CHECK (data_origin IN ('live', 'demonstration'))"
    )
    op.execute(
        "ALTER TABLE ingestion.import_batch ADD COLUMN origin text NOT NULL DEFAULT 'upload' "
        "CONSTRAINT ck_import_batch_origin CHECK (origin IN ('upload', 'seed'))"
    )
    op.execute(_guard(with_origin=True))
    op.execute(
        """
        CREATE FUNCTION ingestion.guard_batch_origin() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.origin = 'seed' AND NOT EXISTS (
                SELECT 1 FROM core.tenant t
                WHERE t.id = NEW.tenant_id AND t.data_origin = 'demonstration') THEN
                RAISE EXCEPTION 'seeded batches are only allowed in a demonstration tenant'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION ingestion.guard_batch_origin() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER guard_batch_origin BEFORE INSERT ON ingestion.import_batch "
        "FOR EACH ROW EXECUTE FUNCTION ingestion.guard_batch_origin()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER guard_batch_origin ON ingestion.import_batch")
    op.execute("DROP FUNCTION ingestion.guard_batch_origin()")
    op.execute(_guard(with_origin=False))
    op.execute("ALTER TABLE ingestion.import_batch DROP COLUMN origin")
    op.execute("ALTER TABLE core.tenant DROP COLUMN data_origin")
