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

from memreda.catalog.api import CatalogRepository
from memreda.core.tenancy import TenantRepository
from memreda.forecasting.api import ForecastRunRepository
from memreda.ingestion.api import IngestionRepository, ObjectStore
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


@dataclass(frozen=True, slots=True)
class CatalogPorts:
    catalog: CatalogRepository


@dataclass(frozen=True, slots=True)
class WorkspacePorts:
    """Read-only ports for the workspace screens (tenant context, quality summaries)."""

    tenants: TenantRepository
    catalog: CatalogRepository
    ingestion: IngestionRepository


@dataclass(frozen=True, slots=True)
class ForecastingPorts:
    """Read-only ports for forecast previews: tenant context, catalog, and observations."""

    tenants: TenantRepository
    catalog: CatalogRepository
    ingestion: IngestionRepository
    forecast_runs: ForecastRunRepository  # stored runs (task 19); previews never write


@dataclass(frozen=True, slots=True)
class IngestionPorts:
    """Ingestion use cases read the catalog through its public API and write
    ingestion data, all in one transaction. The object store is outside the
    transaction; objects are content-addressed, so an orphan is harmless."""

    catalog: CatalogRepository
    ingestion: IngestionRepository
    objects: ObjectStore
