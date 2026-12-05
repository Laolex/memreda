"""FastAPI application factory and composition root.

This is the only place that wires infrastructure adapters (module
``persistence`` packages, the SQL unit of work, the authenticator) into the
application layer. Run locally with: ``uvicorn memreda.app:create_app --factory``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import Connection, Engine

from memreda import health
from memreda.application.backtests import BacktestService
from memreda.application.catalog import CatalogService
from memreda.application.decisions import DecideOnRecommendationHandler
from memreda.application.demo_access import DemoAccessService
from memreda.application.forecasting import ForecastingService
from memreda.application.ingestion import IngestionService
from memreda.application.unit_of_work import (
    CatalogPorts,
    DecisionPorts,
    ForecastingPorts,
    IngestionPorts,
    WorkspacePorts,
)
from memreda.application.workspace import WorkspaceService
from memreda.catalog.persistence.repository import SqlCatalogRepository
from memreda.core.auth import (
    Authenticator,
    DemoTokenAuthenticator,
    DevTokenAuthenticator,
    RejectAllAuthenticator,
)
from memreda.core.clock import Clock, SystemClock
from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.problems import install_problem_handlers
from memreda.core.runmeta import collect_run_metadata
from memreda.core.tenants import SqlTenantRepository
from memreda.core.unit_of_work import SqlUnitOfWork
from memreda.forecasting.api import RULE_V1, ModelConfig
from memreda.forecasting.persistence.repository import SqlForecastRunRepository
from memreda.ingestion.api import Limits, ObjectStore
from memreda.ingestion.persistence.object_store import FilesystemObjectStore
from memreda.ingestion.persistence.repository import SqlIngestionRepository
from memreda.ledger.persistence.repository import SqlLedgerRepository
from memreda.recommendation.persistence.repository import SqlRecommendationRepository
from memreda.web import (
    backtests,
    catalog,
    decisions,
    demo_access,
    forecasting,
    ingestion,
    workspace,
)


def bind_decision_ports(conn: Connection, tenant_id: UUID) -> DecisionPorts:
    """Build the decision use case's ports on one shared connection."""
    return DecisionPorts(
        recommendations=SqlRecommendationRepository(conn, tenant_id),
        ledger=SqlLedgerRepository(conn, tenant_id),
    )


def decision_unit_of_work(settings: Settings, engine: Engine) -> SqlUnitOfWork[DecisionPorts]:
    return SqlUnitOfWork(
        engine,
        bind_decision_ports,
        lock_timeout_ms=settings.db_lock_timeout_ms,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )


def catalog_unit_of_work(settings: Settings, engine: Engine) -> SqlUnitOfWork[CatalogPorts]:
    return SqlUnitOfWork(
        engine,
        lambda conn, tenant: CatalogPorts(SqlCatalogRepository(conn, tenant)),
        lock_timeout_ms=settings.db_lock_timeout_ms,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )


def ingestion_unit_of_work(
    settings: Settings, engine: Engine, objects: ObjectStore
) -> SqlUnitOfWork[IngestionPorts]:
    def bind(conn: Connection, tenant: UUID) -> IngestionPorts:
        return IngestionPorts(
            catalog=SqlCatalogRepository(conn, tenant),
            ingestion=SqlIngestionRepository(conn, tenant),
            objects=objects,
        )

    return SqlUnitOfWork(
        engine,
        bind,
        lock_timeout_ms=settings.db_lock_timeout_ms,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )


def workspace_unit_of_work(settings: Settings, engine: Engine) -> SqlUnitOfWork[WorkspacePorts]:
    return SqlUnitOfWork(
        engine,
        lambda conn, tenant: WorkspacePorts(
            tenants=SqlTenantRepository(conn, tenant),
            catalog=SqlCatalogRepository(conn, tenant),
            ingestion=SqlIngestionRepository(conn, tenant),
        ),
        lock_timeout_ms=settings.db_lock_timeout_ms,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )


def forecasting_unit_of_work(settings: Settings, engine: Engine) -> SqlUnitOfWork[ForecastingPorts]:
    return SqlUnitOfWork(
        engine,
        lambda conn, tenant: ForecastingPorts(
            tenants=SqlTenantRepository(conn, tenant),
            catalog=SqlCatalogRepository(conn, tenant),
            ingestion=SqlIngestionRepository(conn, tenant),
            forecast_runs=SqlForecastRunRepository(conn, tenant),
        ),
        lock_timeout_ms=settings.db_lock_timeout_ms,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )


def ingestion_limits(settings: Settings) -> Limits:
    return Limits(
        max_file_bytes=settings.ingest_max_file_bytes,
        max_rows=settings.ingest_max_rows,
        max_columns=settings.ingest_max_columns,
        max_cell_chars=settings.ingest_max_cell_chars,
        max_blank_lines=settings.ingest_max_blank_lines,
    )


def build_authenticator(settings: Settings, clock: Clock) -> Authenticator:
    if settings.dev_auth_enabled:
        assert settings.dev_auth_secret is not None  # noqa: S101 - guaranteed by Settings
        return DevTokenAuthenticator(
            settings.dev_auth_secret.get_secret_value(), clock, settings.env
        )
    if settings.demo_access_enabled:
        assert settings.demo_access_secret is not None  # noqa: S101 - guaranteed by Settings
        assert settings.demo_tenant_id is not None  # noqa: S101 - guaranteed by Settings
        return DemoTokenAuthenticator(
            settings.demo_access_secret.get_secret_value(), settings.demo_tenant_id, clock
        )
    return RejectAllAuthenticator()


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    clock: Clock | None = None,
) -> FastAPI:
    """Build the application.

    Raises ``pydantic.ValidationError`` for invalid configuration, for example
    development authentication enabled in production. The process must not start.
    """
    settings = settings if settings is not None else Settings()
    clock = clock if clock is not None else SystemClock()
    owns_engine = engine is None
    db_engine = engine if engine is not None else create_db_engine(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if owns_engine:
            db_engine.dispose()

    app = FastAPI(
        title="Memreda",
        version=version("memreda"),
        lifespan=lifespan,
        docs_url="/docs" if settings.env != "prod" else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.env != "prod" else None,
    )
    app.state.settings = settings
    app.state.engine = db_engine
    app.state.clock = clock
    app.state.authenticator = build_authenticator(settings, clock)
    if isinstance(app.state.authenticator, DemoTokenAuthenticator):
        assert settings.demo_access_password is not None  # noqa: S101 - guaranteed by Settings
        assert settings.demo_tenant_id is not None  # noqa: S101 - guaranteed by Settings
        app.state.demo_access = DemoAccessService(
            forecasting_unit_of_work(settings, db_engine),
            clock,
            password=settings.demo_access_password.get_secret_value(),
            tenant_id=settings.demo_tenant_id,
            issue=app.state.authenticator.issue,
            ttl_seconds=settings.demo_token_ttl_seconds,
        )
    app.state.decide_on_recommendation = DecideOnRecommendationHandler(
        decision_unit_of_work(settings, db_engine), clock
    )
    objects = FilesystemObjectStore(settings.object_store_path)
    app.state.prepare_upload_staging = objects.ensure_staging_dir
    app.state.catalog = CatalogService(catalog_unit_of_work(settings, db_engine), clock)
    app.state.workspace = WorkspaceService(
        workspace_unit_of_work(settings, db_engine), clock, ingestion_limits(settings)
    )
    # rule_v1 (approved at the task 17 checkpoint, active since task 20a). Previews and stored
    # runs share one configuration so a run equals its preview (I-F22); neither computes
    # cumulative windows until task 24 has measured their cost.
    app.state.forecasting = ForecastingService(
        forecasting_unit_of_work(settings, db_engine),
        clock,
        collect_run_metadata(os.environ),
        policy=RULE_V1,
        model_config=ModelConfig(windows=False),
        windows_off_reason="deferred_performance",
    )
    app.state.backtests = BacktestService(
        forecasting_unit_of_work(settings, db_engine), clock, policy=RULE_V1
    )
    app.state.ingestion = IngestionService(
        ingestion_unit_of_work(settings, db_engine, objects), clock, ingestion_limits(settings)
    )
    install_problem_handlers(app)
    app.include_router(health.router)
    app.include_router(demo_access.router)
    app.include_router(decisions.router)
    app.include_router(catalog.router)
    app.include_router(ingestion.router)
    app.include_router(workspace.router)
    app.include_router(forecasting.router)
    app.include_router(backtests.router)
    return app
