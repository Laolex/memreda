"""Demo access for the public demonstration (docs/deploy-demo.md).

A visitor exchanges a shared password for a short-lived token pinned to one tenant. The
token is only issued when that tenant exists and its ``data_origin`` is ``demonstration``,
so a misconfigured deployment cannot open live data. Failed attempts are limited per client.
"""

from __future__ import annotations

import hmac
import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from memreda.application.common import NotFound
from memreda.application.unit_of_work import ForecastingPorts, UnitOfWork
from memreda.core.clock import Clock
from memreda.core.errors import AuthenticationRequired, DomainError
from memreda.core.tenancy import DataOrigin

MAX_FAILURES = 10
FAILURE_WINDOW = timedelta(minutes=10)


class TooManyAttempts(DomainError):
    def __init__(self) -> None:
        super().__init__(
            "too_many_attempts", 429, "Too many attempts", "Try again in a few minutes."
        )


class DemoAccessService:
    def __init__(
        self,
        uow: UnitOfWork[ForecastingPorts],
        clock: Clock,
        *,
        password: str,
        tenant_id: UUID,
        issue: Callable[[int], tuple[str, datetime]],  # ttl seconds -> (header value, expiry)
        ttl_seconds: int,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._password = password.encode()
        self._tenant = tenant_id
        self._issue = issue
        self._ttl = ttl_seconds
        self._failures: dict[str, deque[datetime]] = {}
        self._lock = threading.Lock()

    def _recent_failures(self, client: str, now: datetime) -> deque[datetime]:
        times = self._failures.setdefault(client, deque())
        while times and now - times[0] > FAILURE_WINDOW:
            times.popleft()
        return times

    def sign_in(self, password: str, client: str) -> tuple[str, datetime, UUID]:
        now = self._clock.now()
        with self._lock:
            if len(self._recent_failures(client, now)) >= MAX_FAILURES:
                raise TooManyAttempts()
        if not hmac.compare_digest(password.encode(), self._password):
            with self._lock:
                self._recent_failures(client, now).append(now)
            raise AuthenticationRequired("invalid_password", "The demo password is not correct.")
        with self._uow.transaction(self._tenant) as tx:
            tenant = tx.tenants.get()
        if tenant is None or tenant.data_origin is not DataOrigin.DEMONSTRATION:
            raise NotFound("demo_tenant")  # never open a live tenant through demo access
        token, expires = self._issue(self._ttl)
        return token, expires, self._tenant
