"""Forecasting tables: runs, series, daily points, cumulative windows (oracle-forecasting task 18).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02

Design 7.1, with the task 17 requirement that nothing here depends on a particular policy:
the run keeps the policy id, version and canonical definition (inside ``config``, hashed in
``config_sha256``), and each series keeps every candidate the policy named in
``fallback_chain``. Everything is insert-only for the app role and protected by the
append-only trigger (I-F6). Rules that span rows are declarative where possible:

* a point or window can only reference a ``produced`` series (I-F21), and a window only one
  whose ``windows_unavailable_reason`` is NULL, through composite foreign keys onto
  constant columns;
* ``horizon_step = target_date - origin_date`` and the discrete-integer rule are row CHECKs on
  columns carried by those foreign keys;
* run completeness (I-F18) is a deferred constraint trigger checked at commit, on the run and
  on every series row, so rows cannot be added to a committed run later.
"""

from collections.abc import Sequence
from itertools import pairwise

from alembic import context, op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_PREDICATE = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
HEX64 = "~ '^[0-9a-f]{64}$'"
TABLES = (
    "forecasting.forecast_run",
    "forecasting.forecast_series",
    "forecasting.forecast_point",
    "forecasting.forecast_window",
)
LEVELS = ("q0010", "q0050", "q0100", "q0250", "q0500", "q0750", "q0900", "q0950", "q0990")
REASONS = (
    "unsupported_input", "cold_start", "stale_history", "censored_history",
    "insufficient_history", "no_demand_observed", "model_ineligible", "model_failure",
)  # fmt: skip
WINDOW_REASONS = ("no_joint_distribution", "deferred_performance", "disabled_by_config")


def _app_role() -> str:
    role = context.config.attributes["app_role"]
    return op.get_bind().dialect.identifier_preparer.quote(role)


def _in(values: Sequence[str]) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


def _quantile_columns() -> str:
    """Nine nonnegative, ordered quantiles; whole numbers when the series is discrete."""
    cols = ",\n".join(f"            {q} numeric(24, 6) NOT NULL" for q in LEVELS)
    ordered = " AND ".join(f"{a} <= {b}" for a, b in pairwise(LEVELS))
    whole = " AND ".join(f"{q} = trunc({q})" for q in LEVELS)
    return (
        f"{cols},\n"
        "            mean_base_qty numeric(24, 6) NOT NULL CHECK (mean_base_qty >= 0),\n"
        f"            CONSTRAINT ck_quantiles_ordered CHECK (0 <= q0010 AND {ordered}),\n"
        f"            CONSTRAINT ck_quantiles_whole CHECK (NOT is_discrete OR ({whole}))"
    )


CHAIN_FUNCTION = """
CREATE FUNCTION forecasting.chain_is_valid(
    chain jsonb, outcome text, model_id text, requested_model text
) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    entry jsonb;
    seen text[] := '{}';
    selected_at int := NULL;
    i int := 0;
BEGIN
    IF jsonb_typeof(chain) IS DISTINCT FROM 'array' OR jsonb_array_length(chain) = 0 THEN
        RETURN false;
    END IF;
    FOR entry IN SELECT value FROM jsonb_array_elements(chain) LOOP
        i := i + 1;
        IF jsonb_typeof(entry) IS DISTINCT FROM 'object'
           OR jsonb_typeof(entry -> 'model_id') IS DISTINCT FROM 'string'
           OR jsonb_typeof(entry -> 'version') IS DISTINCT FROM 'string'
           OR jsonb_typeof(entry -> 'reasons') IS DISTINCT FROM 'array'
           OR NOT (entry ->> 'status') = ANY (ARRAY['selected', 'ineligible', 'failed',
                   'skipped', 'not_applicable', 'not_tried'])
           OR (entry ->> 'model_id') = ANY (seen) THEN
            RETURN false;
        END IF;
        seen := seen || (entry ->> 'model_id');
        IF entry ->> 'status' = 'selected' THEN
            IF selected_at IS NOT NULL OR entry ->> 'model_id' IS DISTINCT FROM model_id THEN
                RETURN false;
            END IF;
            selected_at := i;
        ELSIF entry ->> 'status' = 'not_tried' THEN
            IF selected_at IS NULL THEN RETURN false; END IF;
        ELSIF selected_at IS NOT NULL THEN
            RETURN false;  -- after the selected model only not_tried entries may follow
        END IF;
    END LOOP;
    RETURN (selected_at IS NOT NULL) = (outcome = 'produced')
       AND requested_model = ANY (seen);
END
$$
"""


def _create_run_and_series() -> None:
    op.execute(
        f"""
        CREATE TABLE forecasting.forecast_run (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            store_id uuid NOT NULL,
            client_request_id uuid NOT NULL,
            origin_date date NOT NULL,
            horizon_days smallint NOT NULL CHECK (horizon_days BETWEEN 1 AND 28),
            as_of timestamptz NOT NULL,
            generated_at timestamptz NOT NULL,
            requested_by text NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 320),
            actor_kind text NOT NULL CHECK (actor_kind IN ('human', 'service')),
            policy_id text NOT NULL CHECK (length(policy_id) BETWEEN 1 AND 64),
            policy_version text NOT NULL CHECK (length(policy_version) BETWEEN 1 AND 32),
            config jsonb NOT NULL,
            config_sha256 char(64) NOT NULL CHECK (config_sha256 {HEX64}),
            quantile_grid text NOT NULL CHECK (quantile_grid = 'q9-v1'),
            seed bigint NOT NULL CHECK (seed >= 0),
            code_version text NOT NULL,
            lock_sha256 text NOT NULL,
            platform jsonb NOT NULL CHECK (jsonb_typeof(platform) = 'object'),
            run_flags text[] NOT NULL,
            status text NOT NULL CHECK (status IN ('completed', 'completed_with_failures')),
            series_requested integer NOT NULL CHECK (series_requested BETWEEN 1 AND 100),
            series_produced integer NOT NULL CHECK (series_produced BETWEEN 0 AND series_requested),
            data_origin text NOT NULL CHECK (data_origin IN ('live', 'demonstration')),
            run_sha256 char(64) NOT NULL CHECK (run_sha256 {HEX64}),
            CONSTRAINT ck_forecast_run_policy_in_config CHECK (
                config -> 'policy' ->> 'policy_id' = policy_id
                AND config -> 'policy' ->> 'version' = policy_version),
            CONSTRAINT ck_forecast_run_status CHECK (
                (status = 'completed') = (series_produced = series_requested)),
            CONSTRAINT uq_forecast_run_client_request UNIQUE (tenant_id, client_request_id),
            CONSTRAINT uq_forecast_run_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_forecast_run_shape
                UNIQUE (tenant_id, id, store_id, origin_date, horizon_days),
            CONSTRAINT fk_forecast_run_store FOREIGN KEY (tenant_id, store_id)
                REFERENCES catalog.store (tenant_id, id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE forecasting.forecast_series (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            run_id uuid NOT NULL,
            store_id uuid NOT NULL,
            origin_date date NOT NULL,
            horizon_days smallint NOT NULL,
            product_id uuid NOT NULL,
            position smallint NOT NULL CHECK (position >= 0),  -- request order
            role text NOT NULL CHECK (role IN ('primary', 'baseline')),
            outcome text NOT NULL CHECK (outcome IN ('produced', 'not_produced')),
            reason_code text CHECK (reason_code IN {_in(REASONS)}),
            reason_detail jsonb NOT NULL CHECK (jsonb_typeof(reason_detail) = 'object'),
            contributing_conditions text[] NOT NULL,
            exposure jsonb NOT NULL CHECK (jsonb_typeof(exposure) = 'object'),
            degraded boolean NOT NULL,
            requested_model text NOT NULL,
            model_id text,
            model_version text,
            model_params jsonb,
            fallback_chain jsonb NOT NULL,
            base_unit text NOT NULL,
            is_discrete boolean NOT NULL,
            series_class text NOT NULL,
            data_summary jsonb NOT NULL CHECK (jsonb_typeof(data_summary) = 'object'),
            quality_flags text[] NOT NULL,
            input_sha256 char(64) NOT NULL CHECK (input_sha256 {HEX64}),
            input_format text NOT NULL CHECK (input_format = 'fcast-input-v1'),
            input_batch_ids uuid[] NOT NULL,
            series_seed bigint NOT NULL CHECK (series_seed >= 0),
            output_sha256 char(64) CHECK (output_sha256 {HEX64}),
            windows_unavailable_reason text
                CHECK (windows_unavailable_reason IN {_in(WINDOW_REASONS)}),
            has_windows boolean GENERATED ALWAYS AS
                (outcome = 'produced' AND windows_unavailable_reason IS NULL) STORED,
            value_kind text NOT NULL DEFAULT 'estimated' CHECK (value_kind = 'estimated'),
            CONSTRAINT ck_forecast_series_reason
                CHECK ((reason_code IS NULL) = (outcome = 'produced')),
            CONSTRAINT ck_forecast_series_model CHECK (
                (outcome = 'produced') = (model_id IS NOT NULL)
                AND (model_id IS NULL) = (model_version IS NULL)
                AND (model_id IS NULL) = (model_params IS NULL)
                AND (model_id IS NULL) = (output_sha256 IS NULL)),
            CONSTRAINT ck_forecast_series_windows_reason CHECK (
                outcome = 'produced' OR windows_unavailable_reason IS NULL),
            CONSTRAINT ck_forecast_series_chain CHECK (
                forecasting.chain_is_valid(fallback_chain, outcome, model_id, requested_model)),
            CONSTRAINT uq_forecast_series_role UNIQUE (run_id, product_id, role),
            CONSTRAINT uq_forecast_series_position UNIQUE (run_id, position),
            CONSTRAINT uq_forecast_series_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_forecast_series_point_target UNIQUE
                (tenant_id, id, outcome, is_discrete, origin_date, horizon_days),
            CONSTRAINT uq_forecast_series_window_target UNIQUE
                (tenant_id, id, has_windows, is_discrete, horizon_days),
            CONSTRAINT fk_forecast_series_run FOREIGN KEY
                (tenant_id, run_id, store_id, origin_date, horizon_days)
                REFERENCES forecasting.forecast_run
                    (tenant_id, id, store_id, origin_date, horizon_days),
            CONSTRAINT fk_forecast_series_product FOREIGN KEY (tenant_id, product_id)
                REFERENCES catalog.product (tenant_id, id)
        )
        """
    )


def _create_points_and_windows() -> None:
    op.execute(
        f"""
        CREATE TABLE forecasting.forecast_point (
            forecast_id uuid NOT NULL,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            target_date date NOT NULL,
            horizon_step smallint NOT NULL,
            series_outcome text NOT NULL DEFAULT 'produced' CHECK (series_outcome = 'produced'),
            is_discrete boolean NOT NULL,
            origin_date date NOT NULL,
            horizon_days smallint NOT NULL,
{_quantile_columns()},
            distribution_spec jsonb NOT NULL CHECK (jsonb_typeof(distribution_spec) = 'object'),
            CONSTRAINT ck_forecast_point_step CHECK (
                horizon_step = target_date - origin_date
                AND horizon_step BETWEEN 1 AND horizon_days),
            CONSTRAINT pk_forecast_point PRIMARY KEY (forecast_id, target_date),
            CONSTRAINT fk_forecast_point_series FOREIGN KEY
                (tenant_id, forecast_id, series_outcome, is_discrete, origin_date, horizon_days)
                REFERENCES forecasting.forecast_series
                    (tenant_id, id, outcome, is_discrete, origin_date, horizon_days)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE forecasting.forecast_window (
            forecast_id uuid NOT NULL,
            tenant_id uuid NOT NULL REFERENCES core.tenant (id),
            window_days smallint NOT NULL,
            series_has_windows boolean NOT NULL DEFAULT true CHECK (series_has_windows),
            is_discrete boolean NOT NULL,
            horizon_days smallint NOT NULL,
{_quantile_columns()},
            window_method text NOT NULL CHECK (window_method = 'mc_cumulative_samples'),
            mc_paths integer NOT NULL CHECK (mc_paths >= 10000),
            dependence text NOT NULL CHECK (length(dependence) > 0),
            unsupported_levels text[] NOT NULL,
            CONSTRAINT ck_forecast_window_days CHECK (window_days BETWEEN 1 AND horizon_days),
            CONSTRAINT pk_forecast_window PRIMARY KEY (forecast_id, window_days),
            CONSTRAINT fk_forecast_window_series FOREIGN KEY
                (tenant_id, forecast_id, series_has_windows, is_discrete, horizon_days)
                REFERENCES forecasting.forecast_series
                    (tenant_id, id, has_windows, is_discrete, horizon_days)
        )
        """
    )


COMPLETENESS_FUNCTION = """
CREATE FUNCTION forecasting.check_run_complete() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    r forecasting.forecast_run%ROWTYPE;
    rid uuid;
    problem text;
BEGIN
    IF TG_TABLE_NAME = 'forecast_run' THEN
        rid := NEW.id;
    ELSE
        rid := NEW.run_id;
    END IF;
    SELECT * INTO r FROM forecasting.forecast_run WHERE id = rid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'forecast series without a run' USING ERRCODE = 'foreign_key_violation';
    END IF;
    SELECT CASE
        WHEN count(*) FILTER (WHERE role = 'primary') <> r.series_requested
            THEN 'primary series do not match series_requested'
        WHEN count(*) FILTER (WHERE role = 'primary' AND outcome = 'produced') <> r.series_produced
            THEN 'produced primary series do not match series_produced'
        WHEN count(*) FILTER (WHERE role = 'baseline') <> r.series_produced
            THEN 'baseline rows must match the produced primary series'
        END INTO problem
      FROM forecasting.forecast_series WHERE run_id = r.id;
    IF problem IS NULL AND EXISTS (
        SELECT 1 FROM forecasting.forecast_series b
         WHERE b.run_id = r.id AND b.role = 'baseline' AND NOT EXISTS (
            SELECT 1 FROM forecasting.forecast_series p
             WHERE p.run_id = r.id AND p.role = 'primary' AND p.outcome = 'produced'
               AND p.product_id = b.product_id)) THEN
        problem := 'a baseline row exists for a product whose primary was not produced';
    END IF;
    IF problem IS NULL AND EXISTS (
        SELECT 1 FROM forecasting.forecast_series s
         WHERE s.run_id = r.id AND s.outcome = 'produced'
           AND (SELECT count(*) FROM forecasting.forecast_point p WHERE p.forecast_id = s.id)
               <> r.horizon_days) THEN
        problem := 'a produced series does not have one point per horizon day';
    END IF;
    IF problem IS NULL AND EXISTS (
        SELECT 1 FROM forecasting.forecast_series s
         WHERE s.run_id = r.id AND s.has_windows
           AND (SELECT count(*) FROM forecasting.forecast_window w WHERE w.forecast_id = s.id)
               <> r.horizon_days) THEN
        problem := 'a series with windows does not have one window per horizon day';
    END IF;
    IF problem IS NOT NULL THEN
        RAISE EXCEPTION 'forecast run % is incomplete: %', r.id, problem
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END
$$
"""


def upgrade() -> None:
    app = _app_role()
    op.execute("CREATE SCHEMA forecasting")
    op.execute("REVOKE ALL ON SCHEMA forecasting FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA forecasting TO {app}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA forecasting GRANT SELECT ON TABLES TO {app}")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA forecasting GRANT USAGE, SELECT ON SEQUENCES TO {app}"
    )
    op.execute(CHAIN_FUNCTION)
    op.execute(
        "REVOKE ALL ON FUNCTION forecasting.chain_is_valid(jsonb, text, text, text) FROM PUBLIC"
    )
    op.execute(
        f"GRANT EXECUTE ON FUNCTION forecasting.chain_is_valid(jsonb, text, text, text) TO {app}"
    )
    _create_run_and_series()
    _create_points_and_windows()
    op.execute(COMPLETENESS_FUNCTION)
    op.execute("REVOKE ALL ON FUNCTION forecasting.check_run_complete() FROM PUBLIC")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
        )
        op.execute(f"GRANT INSERT ON {table} TO {app}")
        op.execute(
            f"CREATE TRIGGER append_only_row BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION core.reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION core.reject_mutation()"
        )
    for table in ("forecasting.forecast_run", "forecasting.forecast_series"):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER run_complete AFTER INSERT ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            "EXECUTE FUNCTION forecasting.check_run_complete()"
        )


def downgrade() -> None:
    app = _app_role()
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION forecasting.check_run_complete()")
    op.execute("DROP FUNCTION forecasting.chain_is_valid(jsonb, text, text, text)")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA forecasting REVOKE SELECT ON TABLES FROM {app}")  # noqa: S608
    # constant text plus the role name quoted by the dialect's identifier preparer
    revoke = "ALTER DEFAULT PRIVILEGES IN SCHEMA forecasting REVOKE"
    op.execute(f"{revoke} USAGE, SELECT ON SEQUENCES FROM {app}")  # noqa: S608
    op.execute("DROP SCHEMA forecasting RESTRICT")
