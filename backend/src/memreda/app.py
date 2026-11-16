"""FastAPI application factory and composition root.

Run locally with: ``uvicorn memreda.app:create_app --factory``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version

from fastapi import FastAPI
from sqlalchemy import Engine

from memreda import health
from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.problems import install_problem_handlers


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    """Build the application.

    Raises ``pydantic.ValidationError`` for invalid configuration, for example
    development authentication enabled in production. The process must not start.
    """
    settings = settings if settings is not None else Settings()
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
    install_problem_handlers(app)
    app.include_router(health.router)
    return app
