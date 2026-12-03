"""Forecast runs from the pipeline: request fingerprint, content hash, complete chains (task 19).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04

* ``forecast_run.request_sha256`` (``fcast-request-v1``) identifies the request a client
  sent, so a repeated ``client_request_id`` with another body can be refused;
  ``content_sha256`` (``fcast-content-v1``) is the preview-equivalence hash (I-F22). Both are
  defined in design 7.2a.
* A series refused at gate G0 (``unsupported_input``) could not be built, so it has no input
  hash, data summary, exposure or series class; those four are NULL together, and only then.
* Chains (design 4.5, revised at task 19): after the selected entry nothing is fitted (no
  ``selected`` or ``failed``), so later candidates are ``not_tried``, ``ineligible``,
  ``skipped`` or ``not_applicable``; ``not_tried`` only after it. ``not_evaluated`` marks every
  candidate of a series a data gate refused, and holds exactly when the reason is a gate
  reason, keeping insufficient evidence apart from ineligibility and fit failure.

No run could be stored before this task, so the upgrade refuses to run if any exists rather
than inventing hashes for it. The downgrade keeps stored G0 rows (they are evidence) and
restores 0007's required columns as ``NOT VALID`` checks, enforced for new rows only. It
keeps ``request_sha256`` and ``content_sha256`` with their values (made optional); a later
upgrade makes them required again.
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HEX64 = "~ '^[0-9a-f]{64}$'"
GATE_REASONS = (
    "'unsupported_input', 'cold_start', 'stale_history', 'censored_history', "
    "'insufficient_history', 'no_demand_observed'"
)
UNBUILT = ("input_sha256", "data_summary", "exposure", "series_class")
STATUSES = (
    "'selected', 'ineligible', 'failed', 'skipped', 'not_applicable', 'not_tried', 'not_evaluated'"
)

CHAIN_FUNCTION = """
CREATE OR REPLACE FUNCTION forecasting.chain_is_valid(
    chain jsonb, outcome text, model_id text, requested_model text
) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    entry jsonb;
    status text;
    seen text[] := '{}';
    selected_at int := NULL;
    gated int := 0;
    i int := 0;
BEGIN
    IF chain IS NULL OR jsonb_typeof(chain) IS DISTINCT FROM 'array' THEN
        RETURN false;
    END IF;
    IF jsonb_array_length(chain) = 0 THEN
        RETURN false;
    END IF;
    FOR entry IN SELECT value FROM jsonb_array_elements(chain) LOOP
        i := i + 1;
        IF jsonb_typeof(entry) IS DISTINCT FROM 'object'
           OR jsonb_typeof(entry -> 'model_id') IS DISTINCT FROM 'string'
           OR jsonb_typeof(entry -> 'version') IS DISTINCT FROM 'string'
           OR jsonb_typeof(entry -> 'status') IS DISTINCT FROM 'string'
           OR jsonb_typeof(entry -> 'reasons') IS DISTINCT FROM 'array' THEN
            RETURN false;
        END IF;
        status := entry ->> 'status';
        IF status NOT IN (@STATUSES@) OR (entry ->> 'model_id') = ANY (seen) THEN
            RETURN false;
        END IF;
        IF EXISTS (SELECT 1 FROM jsonb_array_elements(entry -> 'reasons') AS r(v)
                    WHERE jsonb_typeof(r.v) IS DISTINCT FROM 'string') THEN
            RETURN false;
        END IF;
        seen := seen || (entry ->> 'model_id');
        IF status = 'not_evaluated' THEN
            gated := gated + 1;
        END IF;
        IF selected_at IS NOT NULL THEN
            IF status IN ('selected', 'failed') THEN
                RETURN false;  -- nothing is fitted after the selected entry
            END IF;
        ELSIF status = 'selected' THEN
            IF (entry ->> 'model_id') IS DISTINCT FROM model_id THEN
                RETURN false;
            END IF;
            selected_at := i;
        ELSIF status = 'not_tried' THEN
            RETURN false;  -- not_tried only after the selected entry
        END IF;
    END LOOP;
    IF gated <> 0 AND (gated <> i OR selected_at IS NOT NULL) THEN
        RETURN false;  -- not_evaluated is every entry of a not-produced series, or none
    END IF;
    RETURN (selected_at IS NOT NULL) IS NOT DISTINCT FROM (outcome = 'produced')
       AND requested_model IS NOT NULL
       AND requested_model = ANY (seen);
END
$$
""".replace("@STATUSES@", STATUSES)

GATE_CHECK = (
    f"coalesce(reason_code IN ({GATE_REASONS}), false) = "
    "jsonb_path_exists(fallback_chain, '$[*] ? (@.status == \"not_evaluated\")')"
)
UNBUILT_CHECK = (
    " AND ".join(f"(input_sha256 IS NULL) = ({c} IS NULL)" for c in UNBUILT[1:])
    + " AND (input_sha256 IS NOT NULL OR reason_code IS NOT DISTINCT FROM 'unsupported_input')"
)
REFUSE_IF_RUNS = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM forecasting.forecast_run) THEN
        RAISE EXCEPTION 'forecast runs exist; migration 0008 cannot invent their request '
                        'fingerprints (no run could be stored before task 19)';
    END IF;
END
$$
"""


def _load_0007() -> ModuleType:
    path = Path(__file__).with_name("0007_forecasting_null_safe_checks.py")
    spec = importlib.util.spec_from_file_location("migration_0007", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HASH_COLUMNS = ("request_sha256", "content_sha256")


def _has_column(table: str, column: str) -> bool:
    found = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = 'forecasting' "
            "AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return found.first() is not None


def upgrade() -> None:
    if _has_column("forecast_run", "request_sha256"):
        # Re-upgrade after a downgrade kept the hashes: make them required again. A run
        # written under 0007 meanwhile has none, and this fails rather than invent one.
        for column in HASH_COLUMNS:
            op.execute(f"ALTER TABLE forecasting.forecast_run ALTER COLUMN {column} SET NOT NULL")
    else:
        op.execute(REFUSE_IF_RUNS)
        for column in HASH_COLUMNS:
            op.execute(
                f"ALTER TABLE forecasting.forecast_run ADD COLUMN {column} char(64) NOT NULL "
                f"CONSTRAINT ck_forecast_run_{column} CHECK ({column} {HEX64})"
            )
    for column in UNBUILT:
        op.execute(f"ALTER TABLE forecasting.forecast_series ALTER COLUMN {column} DROP NOT NULL")
        # left by a downgrade (see below); the rule is now ck_forecast_series_unbuilt
        op.execute(
            "ALTER TABLE forecasting.forecast_series "
            f"DROP CONSTRAINT IF EXISTS ck_forecast_series_{column}_present"
        )
    op.execute(
        "ALTER TABLE forecasting.forecast_series "
        f"ADD CONSTRAINT ck_forecast_series_unbuilt CHECK ({UNBUILT_CHECK})"
    )
    op.execute(CHAIN_FUNCTION)
    op.execute(
        f"ALTER TABLE forecasting.forecast_series ADD CONSTRAINT ck_forecast_series_gate "
        f"CHECK ({GATE_CHECK})"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE forecasting.forecast_series DROP CONSTRAINT ck_forecast_series_gate")
    op.execute(_load_0007().CHAIN_FUNCTION)
    op.execute("ALTER TABLE forecasting.forecast_series DROP CONSTRAINT ck_forecast_series_unbuilt")
    # 0007 required these columns. Rows stored for a series refused at gate G0 legitimately
    # lack them and are append-only evidence, so they are kept: the requirement comes back as
    # a NOT VALID check, enforced for new rows only.
    for column in UNBUILT:
        op.execute(
            "ALTER TABLE forecasting.forecast_series "
            f"ADD CONSTRAINT ck_forecast_series_{column}_present CHECK ({column} IS NOT NULL) "
            "NOT VALID"
        )
    # The stored hashes are evidence: keep the columns and their values, only optional.
    for column in HASH_COLUMNS:
        op.execute(f"ALTER TABLE forecasting.forecast_run ALTER COLUMN {column} DROP NOT NULL")
