"""FastAPI application factory and composition root.

This is the only place that wires infrastructure adapters (module
``persistence`` packages, the SQL unit of work, the authenticator) into the
application layer. Run locally with: ``uvicorn memreda.app:create_app --factory``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import Connection, Engine

from memreda import health
from memreda.application.decisions import DecideOnRecommendationHandler
from memreda.application.unit_of_work import DecisionPorts
from memreda.core.auth import Authenticator, DevTokenAuthenticator, RejectAllAuthenticator
from memreda.core.clock import Clock, SystemClock
from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.problems import install_problem_handlers
from memreda.core.unit_of_work import SqlUnitOfWork
from memreda.ledger.persistence.repository import SqlLedgerRepository
from memreda.recommendation.persistence.repository import SqlRecommendationRepository
from memreda.web import decisions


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


def build_authenticator(settings: Settings, clock: Clock) -> Authenticator:
    if settings.dev_auth_enabled:
        assert settings.dev_auth_secret is not None  # noqa: S101 - guaranteed by Settings
        return DevTokenAuthenticator(
            settings.dev_auth_secret.get_secret_value(), clock, settings.env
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
    app.state.decide_on_recommendation = DecideOnRecommendationHandler(
        decision_unit_of_work(settings, db_engine), clock
    )
    install_problem_handlers(app)
    app.include_router(health.router)
    app.include_router(decisions.router)
    return app
