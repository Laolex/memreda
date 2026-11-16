"""Table definitions for the ``recommendation`` schema (DDL lives in migrations)."""

from __future__ import annotations

from sqlalchemy import CHAR, Column, DateTime, Integer, Table, Text, Uuid

from memreda.core.db import module_metadata

metadata = module_metadata("recommendation")

recommendation = Table(
    "recommendation",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("state", Text, nullable=False),
    Column("version", Integer, nullable=False),
    Column("content_sha256", CHAR(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

decision = Table(
    "decision",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("tenant_id", Uuid, nullable=False),
    Column("recommendation_id", Uuid, nullable=False),
    Column("recommendation_version", Integer, nullable=False),
    Column("action", Text, nullable=False),
    Column("resulting_state", Text, nullable=False),
    Column("actor_subject", Text, nullable=False),
    Column("actor_kind", Text, nullable=False),
    Column("reason", Text),
    Column("idempotency_key", Uuid, nullable=False),
    Column("request_sha256", CHAR(64), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=False),
)
