"""RFC 9457 problem details for every error response.

Every error body is ``application/problem+json`` with a stable ``code``.
Responses never include request values, stack traces, or exception messages
from unexpected errors; those are correlated through ``correlation_id``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

PROBLEM_MEDIA_TYPE = "application/problem+json"
CORRELATION_HEADER = "X-Correlation-ID"

logger = logging.getLogger("memreda.errors")

_HTTP_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
}


class DomainError(Exception):
    """An expected failure with a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        status: int,
        title: str,
        detail: str | None = None,
        **extensions: Any,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.title = title
        self.detail = detail
        self.extensions = extensions


def correlation_id(request: Request) -> str:
    value = request.scope.get("state", {}).get("correlation_id")
    return value if isinstance(value, str) else str(uuid.uuid4())


def problem_response(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    extensions: dict[str, Any] | None = None,
) -> JSONResponse:
    cid = correlation_id(request)
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": title,
        "status": status,
        "code": code,
        "instance": request.url.path,
        "correlation_id": cid,
    }
    if detail is not None:
        body["detail"] = detail
    for key, value in (extensions or {}).items():
        body.setdefault(key, value)  # extensions never override standard members
    return JSONResponse(
        body, status_code=status, media_type=PROBLEM_MEDIA_TYPE, headers={CORRELATION_HEADER: cid}
    )


class CorrelationIdMiddleware:
    """Assign a fresh correlation ID to each request and echo it in the response.

    Client-supplied IDs are not trusted, to keep log correlation unforgeable.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cid = str(uuid.uuid4())
        scope.setdefault("state", {})["correlation_id"] = cid

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(k.lower() == CORRELATION_HEADER.lower().encode() for k, _ in headers):
                    headers.append((CORRELATION_HEADER.encode(), cid.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_header)


async def _domain_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, DomainError):
        raise exc
    return problem_response(
        request,
        status=exc.status,
        code=exc.code,
        title=exc.title,
        detail=exc.detail,
        extensions=exc.extensions,
    )


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        raise exc
    # Submitted values ("input") are deliberately not echoed back.
    errors = [
        {"loc": list(err.get("loc", ())), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return problem_response(
        request,
        status=422,
        code="validation_error",
        title="Request validation failed",
        extensions={"errors": errors},
    )


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        raise exc
    return problem_response(
        request,
        status=exc.status_code,
        code=_HTTP_CODES.get(exc.status_code, "http_error"),
        title=_title_for(exc.status_code),
    )


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    cid = correlation_id(request)
    logger.error(
        "unhandled exception",
        exc_info=exc,
        extra={"correlation_id": cid, "path": request.url.path},
    )
    return problem_response(
        request, status=500, code="internal_error", title="Internal server error"
    )


def _title_for(status: int) -> str:
    from http import HTTPStatus

    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "HTTP error"


def install_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _domain_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected_error)
    app.add_middleware(CorrelationIdMiddleware)
