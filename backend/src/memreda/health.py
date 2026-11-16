"""Liveness and readiness endpoints. These are the only unauthenticated routes."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from memreda.core.db import check_database
from memreda.core.problems import DomainError

logger = logging.getLogger("memreda.health")

router = APIRouter(tags=["health"])


class HealthStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"]
    version: str


class ReadinessStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ready"]
    database: Literal["ok"]


@router.get("/healthz", response_model=HealthStatus)
def healthz(request: Request) -> HealthStatus:
    """Liveness: the process is running. Does not touch the database."""
    return HealthStatus(status="ok", version=request.app.version)


@router.get("/readyz", response_model=ReadinessStatus)
def readyz(request: Request) -> ReadinessStatus:
    """Readiness: the database accepts connections."""
    engine: Engine = request.app.state.engine
    try:
        check_database(engine)
    except SQLAlchemyError as exc:
        # Log only the exception class; messages can contain host or user names.
        logger.warning("database readiness check failed: %s", type(exc).__name__)
        raise DomainError(
            code="database_unavailable",
            status=503,
            title="Database unavailable",
        ) from None
    return ReadinessStatus(status="ready", database="ok")
