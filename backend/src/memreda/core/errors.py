"""Framework-free error types shared by every layer.

Each error has a stable machine-readable ``code`` and an HTTP-style ``status``
so the web layer can render it as RFC 9457 problem details without the domain
importing any HTTP framework.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class DomainError(Exception):
    """An expected failure with a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        status: int,
        title: str,
        detail: str | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        **extensions: Any,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.title = title
        self.detail = detail
        self.headers: dict[str, str] = dict(headers or {})
        self.extensions = extensions


class AuthenticationRequired(DomainError):
    """No valid credentials. Never treated as an anonymous or default actor."""

    def __init__(self, code: str = "unauthenticated", detail: str | None = None) -> None:
        super().__init__(
            code,
            401,
            "Authentication required",
            detail,
            headers={"WWW-Authenticate": 'Dev realm="memreda"'},
        )


class PermissionDenied(DomainError):
    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code, 403, "Permission denied", detail)


class TransactionConflict(DomainError):
    """A concurrent transaction won (lock timeout, serialization failure,
    deadlock, or a uniqueness race). Nothing was written; the client may retry."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            "transaction_conflict",
            409,
            "Concurrent update conflict",
            "The operation conflicted with a concurrent change. Nothing was saved.",
            retryable=True,
            reason=reason,
        )


class TransactionFailed(DomainError):
    """The transaction could not complete. Nothing was written."""

    def __init__(self, code: str = "transaction_failed", status: int = 500) -> None:
        super().__init__(
            code,
            status,
            "Transaction failed",
            "The operation could not be completed. Nothing was saved.",
            retryable=status == 503,
        )
