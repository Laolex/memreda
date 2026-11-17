"""SQLAlchemy implementation of the unit of work (one database transaction).

``SqlUnitOfWork.transaction(tenant_id)``:

* opens a connection and BEGINs (READ COMMITTED);
* sets ``app.tenant_id`` (transaction-local) so Row-Level Security policies
  scope every statement to the tenant, plus lock and statement timeouts;
* yields the ports built by ``bind`` on that same connection, so every write
  made through them belongs to this one transaction;
* COMMITs when the block exits normally, ROLLs BACK on any exception.

Database failures are translated into explicit errors. The connection and
transaction are always released. Nothing is retried automatically.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from memreda.core.errors import DomainError, TransactionConflict, TransactionFailed

logger = logging.getLogger("memreda.transactions")

# PostgreSQL SQLSTATEs that mean "a concurrent transaction won; retry may succeed".
_CONFLICT_SQLSTATES = {
    "40001": "serialization_failure",
    "40P01": "deadlock_detected",
    "55P03": "lock_not_available",
    "23505": "unique_violation",
}
_CONNECTION_SQLSTATE_PREFIX = "08"


def _sqlstate(exc: DBAPIError) -> str | None:
    state = getattr(exc.orig, "sqlstate", None)
    return state if isinstance(state, str) else None


def translate_database_error(exc: SQLAlchemyError) -> DomainError:
    """Map a database exception to a stable error. Messages are not exposed."""
    if isinstance(exc, DBAPIError):
        state = _sqlstate(exc)
        if state in _CONFLICT_SQLSTATES:
            return TransactionConflict(_CONFLICT_SQLSTATES[state])
        if state == "23503":
            return DomainError(
                "referenced_entity_missing",
                409,
                "Referenced entity does not exist",
                "A referenced tenant, store, product or other record does not exist.",
            )
        if exc.connection_invalidated or (state or "").startswith(_CONNECTION_SQLSTATE_PREFIX):
            return TransactionFailed("database_unavailable", 503)
        if state is None and type(exc.orig).__name__ == "OperationalError":
            return TransactionFailed("database_unavailable", 503)
    return TransactionFailed()


class SqlUnitOfWork[T_co]:
    def __init__(
        self,
        engine: Engine,
        bind: Callable[[Connection, UUID], T_co],
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
        self._engine = engine
        self._bind = bind
        self._lock_timeout_ms = lock_timeout_ms
        self._statement_timeout_ms = statement_timeout_ms

    @contextmanager
    def transaction(self, tenant_id: UUID) -> Iterator[T_co]:
        try:
            with self._engine.connect() as conn, conn.begin():
                conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :tenant, true),"
                        " set_config('lock_timeout', :lock, true),"
                        " set_config('statement_timeout', :stmt, true),"
                        " set_config('TimeZone', 'UTC', true)"
                    ),
                    {
                        "tenant": str(tenant_id),
                        "lock": f"{self._lock_timeout_ms}ms",
                        "stmt": f"{self._statement_timeout_ms}ms",
                    },
                )
                yield self._bind(conn, tenant_id)
        except SQLAlchemyError as exc:
            error = translate_database_error(exc)
            cause = exc.orig if isinstance(exc, DBAPIError) else exc
            logger.warning("transaction rolled back: %s (%s)", error.code, type(cause).__name__)
            raise error from exc
