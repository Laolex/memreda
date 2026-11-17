"""core.tenant, catalog tables, and tenant foreign keys everywhere.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-17

* ``core.tenant`` is the root of tenant ownership. Every tenant table gets
  ``FOREIGN KEY (tenant_id) REFERENCES core.tenant``; tables that reference a
  tenant-owned row use a composite ``(tenant_id, <id>)`` foreign key, so a row
  can never point at another tenant's data (ADR 0003).
* Catalog tables are insert-only for the app role in v1 (no UPDATE/DELETE
  grant): SELECT comes from default privileges (0002), INSERT is granted here.
* ``btree_gist`` (a trusted extension) backs the exclusion constraint that
  forbids overlapping supplier-terms validity windows.
"""

from collections.abc import Sequence

from alembic import context, op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_PREDICATE = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
CODE_CHECK = "~ '^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$'"
CATALOG_TABLES = (
    "catalog.store",
    "catalog.product",
    "catalog.unit_conversion",
    "catalog.product_alias",
    "catalog.supplier",
    "catalog.supplier_product_terms",
)
EXISTING_TENANT_TABLES = (
    "recommendation.recommendation",
    "recommendation.decision",
    "ledger.entry",
)


def _app_role() -> str:
    role = context.config.attributes["app_role"]
    return op.get_bind().dialect.identifier_preparer.quote(role)


def _tenant_rls(table: str, predicate: str = TENANT_PREDICATE) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({predicate}) WITH CHECK ({predicate})"
    )


def _fk_name(table: str) -> str:
    return "fk_" + table.split(".")[1] + "_tenant"


def upgrade() -> None:
    app = _app_role()
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")

    op.execute(
        """
        CREATE TABLE core.tenant (
            id uuid PRIMARY KEY,
            name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
            created_at timestamptz NOT NULL
        )
        """
    )
    _tenant_rls("core.tenant", "id = NULLIF(current_setting('app.tenant_id', true), '')::uuid")
    op.execute(f"GRANT INSERT ON core.tenant TO {app}")

    for table in EXISTING_TENANT_TABLES:
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {_fk_name(table)} "
            "FOREIGN KEY (tenant_id) REFERENCES core.tenant (id)"
        )

    op.execute(
        f"""
        CREATE TABLE catalog.store (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            code text NOT NULL CHECK (code {CODE_CHECK}),
            name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
            timezone text NOT NULL CHECK (length(timezone) > 0),
            created_at timestamptz NOT NULL,
            CONSTRAINT uq_store_tenant_id_code UNIQUE (tenant_id, code),
            CONSTRAINT uq_store_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE catalog.product (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            sku text NOT NULL CHECK (sku {CODE_CHECK}),
            name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
            base_unit text NOT NULL CHECK (base_unit IN ('each', 'kg', 'g', 'litre', 'ml')),
            created_at timestamptz NOT NULL,
            CONSTRAINT uq_product_tenant_id_sku UNIQUE (tenant_id, sku),
            CONSTRAINT uq_product_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE catalog.unit_conversion (
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            product_id uuid NOT NULL,
            unit text NOT NULL CHECK (length(unit) BETWEEN 1 AND 32),
            unit_label text NOT NULL,
            factor numeric(24, 6) NOT NULL CHECK (factor > 0),
            created_at timestamptz NOT NULL,
            CONSTRAINT pk_unit_conversion PRIMARY KEY (tenant_id, product_id, unit),
            CONSTRAINT fk_unit_conversion_product FOREIGN KEY (tenant_id, product_id)
                REFERENCES catalog.product (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE catalog.product_alias (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            product_id uuid NOT NULL,
            source_system text NOT NULL CHECK (length(source_system) BETWEEN 1 AND 64),
            kind text NOT NULL CHECK (kind IN ('code', 'name')),
            value_normalized text NOT NULL CHECK (length(value_normalized) BETWEEN 1 AND 200),
            value_original text NOT NULL,
            created_at timestamptz NOT NULL,
            CONSTRAINT uq_product_alias_key
                UNIQUE (tenant_id, source_system, kind, value_normalized),
            CONSTRAINT fk_product_alias_product FOREIGN KEY (tenant_id, product_id)
                REFERENCES catalog.product (tenant_id, id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE catalog.supplier (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            code text NOT NULL CHECK (code {CODE_CHECK}),
            name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
            created_at timestamptz NOT NULL,
            CONSTRAINT uq_supplier_tenant_id_code UNIQUE (tenant_id, code),
            CONSTRAINT uq_supplier_tenant_id_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE catalog.supplier_product_terms (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            supplier_id uuid NOT NULL,
            product_id uuid NOT NULL,
            pack_size_base_qty numeric(24, 6) NOT NULL CHECK (pack_size_base_qty > 0),
            moq_packs integer NOT NULL CHECK (moq_packs >= 1),
            unit_cost_minor bigint NOT NULL CHECK (unit_cost_minor >= 0),
            currency char(3) NOT NULL CHECK (currency = 'NGN'),
            lead_time_days_min integer NOT NULL,
            lead_time_days_max integer NOT NULL,
            valid_from date NOT NULL,
            valid_to date,
            created_at timestamptz NOT NULL,
            CONSTRAINT ck_supplier_product_terms_lead_time
                CHECK (0 <= lead_time_days_min AND lead_time_days_min <= lead_time_days_max
                       AND lead_time_days_max <= 365),
            CONSTRAINT ck_supplier_product_terms_validity
                CHECK (valid_to IS NULL OR valid_to >= valid_from),
            CONSTRAINT fk_supplier_product_terms_supplier FOREIGN KEY (tenant_id, supplier_id)
                REFERENCES catalog.supplier (tenant_id, id),
            CONSTRAINT fk_supplier_product_terms_product FOREIGN KEY (tenant_id, product_id)
                REFERENCES catalog.product (tenant_id, id),
            CONSTRAINT ex_supplier_product_terms_no_overlap EXCLUDE USING gist (
                tenant_id WITH =, supplier_id WITH =, product_id WITH =,
                daterange(valid_from, valid_to, '[]') WITH &&
            )
        )
        """
    )
    for table in CATALOG_TABLES:
        _tenant_rls(table)
        op.execute(f"GRANT INSERT ON {table} TO {app}")


def downgrade() -> None:
    for table in reversed(CATALOG_TABLES):
        op.execute(f"DROP TABLE {table}")
    for table in EXISTING_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {_fk_name(table)}")
    op.execute("DROP TABLE core.tenant")
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
