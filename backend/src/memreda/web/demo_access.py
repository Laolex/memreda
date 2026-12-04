"""HTTP adapter for demo access (``/api/v1/demo-access``). Unauthenticated by nature: these
are the sign-in routes of the public demonstration (security.md, documented exception)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from memreda.application.common import NotFound
from memreda.application.demo_access import DemoAccessService

router = APIRouter(prefix="/api/v1", tags=["demo-access"])


class DemoAccessStatus(BaseModel):
    enabled: bool


class DemoSignInIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=200)


class DemoSessionOut(BaseModel):
    authorization: str  # the Authorization header value to send with every request
    expires_at: datetime
    tenant_id: UUID
    data_origin: str = "demonstration"


def _service(request: Request) -> DemoAccessService | None:
    service: DemoAccessService | None = getattr(request.app.state, "demo_access", None)
    return service


@router.get("/demo-access", response_model=DemoAccessStatus)
def demo_access_status(request: Request) -> DemoAccessStatus:
    """Whether this deployment offers demo sign-in (the sign-in page shows the form if so)."""
    return DemoAccessStatus(enabled=_service(request) is not None)


@router.post("/demo-access/session", response_model=DemoSessionOut)
def create_demo_session(body: DemoSignInIn, request: Request) -> DemoSessionOut:
    """Exchange the demo password for a token pinned to the demonstration tenant."""
    service = _service(request)
    if service is None:
        raise NotFound("demo_access")
    client = request.client.host if request.client else "unknown"
    token, expires, tenant = service.sign_in(body.password, client)
    return DemoSessionOut(authorization=token, expires_at=expires, tenant_id=tenant)
