"""SQLAlchemy Core tables of schema ``forecasting`` (migration 0006 is the authority)."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import (
    ARRAY,
    CHAR,
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    Numeric,
    SmallInteger,
    Table,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB

from memreda.core.db import module_metadata

metadata = module_metadata("forecasting")
LEVEL_COLUMNS = ("q0010", "q0050", "q0100", "q0250", "q0500", "q0750", "q0900", "q0950", "q0990")


def _quantiles() -> list[Column[Decimal]]:
    return [Column(q, Numeric(24, 6), nullable=False) for q in LEVEL_COLUMNS] + [
        Column("mean_base_qty", Numeric(24, 6), nullable=False)
    ]


forecast_run = Table(
    "forecast_run",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("store_id", Uuid, nullable=False),
    Column("client_request_id", Uuid, nullable=False),
    Column("origin_date", Date, nullable=False),
    Column("horizon_days", SmallInteger, nullable=False),
    Column("as_of", DateTime(timezone=True), nullable=False),
    Column("generated_at", DateTime(timezone=True), nullable=False),
    Column("requested_by", Text, nullable=False),
    Column("actor_kind", Text, nullable=False),
    Column("policy_id", Text, nullable=False),
    Column("policy_version", Text, nullable=False),
    Column("config", JSONB, nullable=False),
    Column("config_sha256", CHAR(64), nullable=False),
    Column("quantile_grid", Text, nullable=False),
    Column("seed", BigInteger, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("lock_sha256", Text, nullable=False),
    Column("platform", JSONB, nullable=False),
    Column("run_flags", ARRAY(Text), nullable=False),
    Column("status", Text, nullable=False),
    Column("series_requested", Integer, nullable=False),
    Column("series_produced", Integer, nullable=False),
    Column("data_origin", Text, nullable=False),
    Column("request_sha256", CHAR(64), nullable=False),
    Column("content_sha256", CHAR(64), nullable=False),
    Column("run_sha256", CHAR(64), nullable=False),
)

forecast_series = Table(
    "forecast_series",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("run_id", Uuid, nullable=False),
    Column("store_id", Uuid, nullable=False),
    Column("origin_date", Date, nullable=False),
    Column("horizon_days", SmallInteger, nullable=False),
    Column("product_id", Uuid, nullable=False),
    Column("position", SmallInteger, nullable=False),
    Column("role", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("reason_code", Text),
    Column("reason_detail", JSONB, nullable=False),
    Column("contributing_conditions", ARRAY(Text), nullable=False),
    Column("exposure", JSONB(none_as_null=True)),
    Column("degraded", Boolean, nullable=False),
    Column("requested_model", Text, nullable=False),
    Column("model_id", Text),
    Column("model_version", Text),
    Column("model_params", JSONB(none_as_null=True)),  # SQL NULL, never JSON null
    Column("fallback_chain", JSONB, nullable=False),
    Column("base_unit", Text, nullable=False),
    Column("is_discrete", Boolean, nullable=False),
    Column("series_class", Text),
    Column("data_summary", JSONB(none_as_null=True)),
    Column("quality_flags", ARRAY(Text), nullable=False),
    Column("input_sha256", CHAR(64)),
    Column("input_format", Text, nullable=False),
    Column("input_batch_ids", ARRAY(Uuid), nullable=False),
    Column("series_seed", BigInteger, nullable=False),
    Column("output_sha256", CHAR(64)),
    Column("windows_unavailable_reason", Text),
    Column("value_kind", Text, nullable=False),
)

forecast_point = Table(
    "forecast_point",
    metadata,
    Column("forecast_id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("target_date", Date, primary_key=True),
    Column("horizon_step", SmallInteger, nullable=False),
    Column("is_discrete", Boolean, nullable=False),
    Column("origin_date", Date, nullable=False),
    Column("horizon_days", SmallInteger, nullable=False),
    *_quantiles(),
    Column("distribution_spec", JSONB, nullable=False),
)

forecast_window = Table(
    "forecast_window",
    metadata,
    Column("forecast_id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("window_days", SmallInteger, primary_key=True),
    Column("is_discrete", Boolean, nullable=False),
    Column("horizon_days", SmallInteger, nullable=False),
    *_quantiles(),
    Column("window_method", Text, nullable=False),
    Column("mc_paths", Integer, nullable=False),
    Column("dependence", Text, nullable=False),
    Column("unsupported_levels", ARRAY(Text), nullable=False),
)
