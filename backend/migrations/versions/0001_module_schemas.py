"""Create the schemas for the first spec's modules and grant USAGE to the app role.

Revision ID: 0001
Revises:
Create Date: 2026-11-16

Only ``core``, ``catalog`` and ``ingestion`` are created: other modules get
their schema in the migration that adds their first table. No tables yet.
The app role receives USAGE only (no CREATE), so it cannot run DDL. Table
privileges are granted per table in later migrations, because some tables
are insert-only (security.md).
"""

from collections.abc import Sequence

from alembic import context, op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMAS = ("core", "catalog", "ingestion")


def _app_role() -> str:
    role = context.config.attributes["app_role"]
    return op.get_bind().dialect.identifier_preparer.quote(role)


def upgrade() -> None:
    app_role = _app_role()
    for schema in SCHEMAS:
        op.execute(f"CREATE SCHEMA {schema}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM PUBLIC")
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {app_role}")


def downgrade() -> None:
    for schema in reversed(SCHEMAS):
        # RESTRICT: refuse to drop a schema that still contains objects.
        op.execute(f"DROP SCHEMA {schema} RESTRICT")
