"""Forecasting checks that hold when a JSON field is missing or null (task 18 review).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03

A CHECK constraint passes when its expression is NULL, and a PL/pgSQL ``IF`` whose condition is
NULL does not take its branch. In 0006 a chain entry without ``status``, and a run whose
``config`` has no ``policy``, made the expressions NULL and so passed. Every test here is now
written with ``jsonb_typeof(...) IS DISTINCT FROM`` / ``IS NOT DISTINCT FROM`` so a missing or
null field is a definite refusal. Also:

* every element of ``reasons`` must be a string;
* ``model_params`` must be a JSON object when present (never JSON ``null``);
* the policy definition in ``config`` must carry ``primary_candidates`` and
  ``baseline_candidates`` as arrays of strings, and at commit every series' chain must list
  exactly those candidates **in that order** (primary chains the primary list, baseline chains
  the baseline list): the stored chain is the execution history of that policy. This relies
  only on the generic shape of a policy (ordered candidate lists), not on any named policy.

0006 is not edited: it is committed and may already be applied. Rows written under 0006 are
not re-validated by the replaced functions; adding the run constraint does validate them.
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "'selected', 'ineligible', 'failed', 'skipped', 'not_applicable', 'not_tried'"

CHAIN_FUNCTION = """
CREATE OR REPLACE FUNCTION forecasting.chain_is_valid(
    chain jsonb, outcome text, model_id text, requested_model text
) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    entry jsonb;
    seen text[] := '{}';
    selected_at int := NULL;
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
        IF (entry ->> 'status') NOT IN (@STATUSES@)
           OR (entry ->> 'model_id') = ANY (seen) THEN
            RETURN false;
        END IF;
        IF EXISTS (SELECT 1 FROM jsonb_array_elements(entry -> 'reasons') AS r(v)
                    WHERE jsonb_typeof(r.v) IS DISTINCT FROM 'string') THEN
            RETURN false;
        END IF;
        seen := seen || (entry ->> 'model_id');
        IF entry ->> 'status' = 'selected' THEN
            IF selected_at IS NOT NULL OR (entry ->> 'model_id') IS DISTINCT FROM model_id THEN
                RETURN false;
            END IF;
            selected_at := i;
        ELSIF entry ->> 'status' = 'not_tried' THEN
            IF selected_at IS NULL THEN
                RETURN false;
            END IF;
        ELSIF selected_at IS NOT NULL THEN
            RETURN false;  -- after the selected entry only not_tried entries may follow
        END IF;
    END LOOP;
    RETURN (selected_at IS NOT NULL) IS NOT DISTINCT FROM (outcome = 'produced')
       AND requested_model IS NOT NULL
       AND requested_model = ANY (seen);
END
$$
""".replace("@STATUSES@", STATUSES)


def _string_array(path: str) -> str:
    """``path`` is a JSON array whose elements are all strings (an empty array is allowed)."""
    return (
        f"jsonb_typeof({path}) IS NOT DISTINCT FROM 'array'"
        f" AND NOT jsonb_path_exists({path}, '$[*] ? (@.type() != \"string\")')"
    )


POLICY_CHECK = f"""
    jsonb_typeof(config) IS NOT DISTINCT FROM 'object'
    AND jsonb_typeof(config -> 'policy') IS NOT DISTINCT FROM 'object'
    AND jsonb_typeof(config -> 'policy' -> 'policy_id') IS NOT DISTINCT FROM 'string'
    AND jsonb_typeof(config -> 'policy' -> 'version') IS NOT DISTINCT FROM 'string'
    AND (config -> 'policy' ->> 'policy_id') IS NOT DISTINCT FROM policy_id
    AND (config -> 'policy' ->> 'version') IS NOT DISTINCT FROM policy_version
    AND {_string_array("config -> 'policy' -> 'primary_candidates'")}
    AND {_string_array("config -> 'policy' -> 'baseline_candidates'")}
    AND jsonb_array_length(config -> 'policy' -> 'primary_candidates') > 0
"""

PARAMS_CHECK = "model_params IS NULL OR jsonb_typeof(model_params) = 'object'"

ORDER_CHECK = """
    IF problem IS NULL AND EXISTS (
        SELECT 1 FROM forecasting.forecast_series s
         WHERE s.run_id = r.id
           AND (SELECT coalesce(jsonb_agg(e -> 'model_id' ORDER BY n), '[]'::jsonb)
                  FROM jsonb_array_elements(s.fallback_chain) WITH ORDINALITY AS c(e, n))
               IS DISTINCT FROM
               (r.config -> 'policy' -> CASE s.role WHEN 'primary' THEN 'primary_candidates'
                                                    ELSE 'baseline_candidates' END)) THEN
        problem := 'a fallback chain does not list the policy''s candidates in order';
    END IF;
"""

_MARKER = "    IF problem IS NOT NULL THEN\n"


def _load_0006() -> ModuleType:
    path = Path(__file__).with_name("0006_forecasting.py")
    spec = importlib.util.spec_from_file_location("migration_0006", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _completeness(original: str) -> str:
    """0006's completeness function plus the ordered-chain check, before the final RAISE."""
    if original.count(_MARKER) != 1:
        raise RuntimeError("0006 completeness function changed; update migration 0007")
    body = original.replace(_MARKER, ORDER_CHECK + _MARKER)
    return body.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def upgrade() -> None:
    old = _load_0006()
    op.execute(CHAIN_FUNCTION)
    op.execute(_completeness(old.COMPLETENESS_FUNCTION))
    op.execute(
        "ALTER TABLE forecasting.forecast_run DROP CONSTRAINT ck_forecast_run_policy_in_config"
    )
    op.execute(
        "ALTER TABLE forecasting.forecast_run "
        f"ADD CONSTRAINT ck_forecast_run_policy_in_config CHECK ({POLICY_CHECK})"
    )
    op.execute(
        "ALTER TABLE forecasting.forecast_series "
        f"ADD CONSTRAINT ck_forecast_series_params CHECK ({PARAMS_CHECK})"
    )


def downgrade() -> None:
    old = _load_0006()
    op.execute("ALTER TABLE forecasting.forecast_series DROP CONSTRAINT ck_forecast_series_params")
    op.execute(
        "ALTER TABLE forecasting.forecast_run DROP CONSTRAINT ck_forecast_run_policy_in_config"
    )
    op.execute(
        "ALTER TABLE forecasting.forecast_run ADD CONSTRAINT ck_forecast_run_policy_in_config "
        "CHECK (config -> 'policy' ->> 'policy_id' = policy_id "
        "AND config -> 'policy' ->> 'version' = policy_version)"
    )
    op.execute(
        old.COMPLETENESS_FUNCTION.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    )
    op.execute(old.CHAIN_FUNCTION.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
