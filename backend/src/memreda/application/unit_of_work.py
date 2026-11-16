"""Unit-of-work contract used by application use cases.

A unit of work is one database transaction scoped to one tenant. Inside the
``with`` block the use case receives ports (module repositories) that all
share that transaction. Leaving the block normally commits; any exception
rolls back every write made through any port. There is no partial commit.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol, TypeVar
from uuid import UUID

from memreda.ledger.api import LedgerRepository
from memreda.recommendation.api import RecommendationRepository

PortsT_co = TypeVar("PortsT_co", covariant=True)


class UnitOfWork(Protocol[PortsT_co]):
    def transaction(self, tenant_id: UUID) -> AbstractContextManager[PortsT_co]:
        """BEGIN; yield ports; COMMIT on normal exit, ROLLBACK on exception.

        Raises ``TransactionConflict`` (retryable, 409) or ``TransactionFailed``
        for database-level failures. Domain errors raised inside the block
        propagate unchanged after the rollback.
        """
        ...


@dataclass(frozen=True, slots=True)
class DecisionPorts:
    """Ports available to the decision use case within one transaction."""

    recommendations: RecommendationRepository
    ledger: LedgerRepository
