"""Public interface of the forecasting module (framework-free, ADR 0006).

The application layer adapts the daily-sales read into ``DayInput`` values and calls these
functions. Nothing here imports ingestion or catalog.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from memreda.forecasting.domain.config import (
    MAX_HORIZON_DAYS,
    QUANTILE_GRID_ID,
    QUANTILE_LEVELS,
    ForecastConfig,
    InvalidConfigDocument,
    ModelConfig,
    PreExposurePolicy,
    config_from_canonical,
)
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.eligibility import matrix
from memreda.forecasting.domain.families import (
    BetaNegativeBinomial,
    GammaPoissonNB,
    ZeroInflatedEmpirical,
    distribution_from_spec,
)
from memreda.forecasting.domain.flags import FLAGS, FlagInfo, Severity, flag_text, is_degraded
from memreda.forecasting.domain.gates import (
    REASON_TEXT,
    GateResult,
    Outcome,
    ReasonCode,
    evaluate_gates,
    unsupported_input_result,
)
from memreda.forecasting.domain.hashing import (
    CONTENT_FORMAT,
    INPUT_FORMAT,
    OUTPUT_FORMAT,
    REQUEST_FORMAT,
    RUN_FORMAT,
    config_document,
    config_sha256,
    content_sha256,
    input_sha256,
    output_sha256,
    request_sha256,
    run_sha256,
)
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastModel,
    ForecastResult,
    ModelFailure,
    validate_result,
)
from memreda.forecasting.domain.models.registry import default_registry
from memreda.forecasting.domain.policy import (
    RULE_V1,
    SLICE_V0,
    AttemptStatus,
    ChainEntry,
    Policy,
    Role,
    RoleResult,
    SeriesForecast,
    UnknownPolicy,
    generate_for_series,
    reject_series,
    run_model,
)
from memreda.forecasting.domain.quantiles import (
    CENTRAL_INTERVALS,
    LEVEL_LABELS,
    LEVELS,
    MEDIAN_INDEX,
    fraction_to_decimal6,
)
from memreda.forecasting.domain.records import (
    InvalidRecord,
    PointRecord,
    RunAlreadyExists,
    RunHeader,
    RunRecord,
    SeriesRecord,
    WindowRecord,
)
from memreda.forecasting.domain.replay import (
    RELATIVE_TOLERANCE,
    Difference,
    ReplayResult,
    ReplayVerdict,
    compare_runs,
)
from memreda.forecasting.domain.series import (
    Censoring,
    DayInput,
    DayState,
    ExposureBasis,
    ExposureEvidence,
    InputStatus,
    RejectedInput,
    SeriesClass,
    SeriesContractError,
    SeriesProfile,
    SeriesView,
    TrainingSeries,
    all_history_exposure,
    build_series,
    profile_series,
    window_only_exposure,
)
from memreda.forecasting.domain.windows import WindowDistribution

__all__ = [
    "CENTRAL_INTERVALS",
    "CONTENT_FORMAT",
    "FLAGS",
    "INPUT_FORMAT",
    "LEVELS",
    "LEVEL_LABELS",
    "MAX_HORIZON_DAYS",
    "MEDIAN_INDEX",
    "OUTPUT_FORMAT",
    "QUANTILE_GRID_ID",
    "QUANTILE_LEVELS",
    "REASON_TEXT",
    "RELATIVE_TOLERANCE",
    "REQUEST_FORMAT",
    "RULE_V1",
    "RUN_FORMAT",
    "SLICE_V0",
    "AttemptStatus",
    "BetaNegativeBinomial",
    "Censoring",
    "ChainEntry",
    "DayForecast",
    "DayInput",
    "DayState",
    "Difference",
    "Eligibility",
    "Empirical",
    "ExposureBasis",
    "ExposureEvidence",
    "FlagInfo",
    "ForecastConfig",
    "ForecastModel",
    "ForecastResult",
    "ForecastRunRepository",
    "GammaPoissonNB",
    "GateResult",
    "InputStatus",
    "InvalidConfigDocument",
    "InvalidRecord",
    "ModelConfig",
    "ModelFailure",
    "Outcome",
    "PointRecord",
    "Policy",
    "PreExposurePolicy",
    "ReasonCode",
    "RejectedInput",
    "ReplayResult",
    "ReplayVerdict",
    "Role",
    "RoleResult",
    "RunAlreadyExists",
    "RunHeader",
    "RunRecord",
    "SeriesClass",
    "SeriesContractError",
    "SeriesForecast",
    "SeriesProfile",
    "SeriesRecord",
    "SeriesView",
    "Severity",
    "TrainingSeries",
    "UnknownPolicy",
    "WindowDistribution",
    "WindowRecord",
    "ZeroInflatedEmpirical",
    "all_history_exposure",
    "build_series",
    "compare_runs",
    "config_document",
    "config_from_canonical",
    "config_sha256",
    "content_sha256",
    "default_registry",
    "distribution_from_spec",
    "evaluate_gates",
    "flag_text",
    "fraction_to_decimal6",
    "generate_for_series",
    "input_sha256",
    "is_degraded",
    "matrix",
    "output_sha256",
    "profile_series",
    "reject_series",
    "request_sha256",
    "run_model",
    "run_sha256",
    "unsupported_input_result",
    "validate_result",
    "window_only_exposure",
]


class ForecastRunRepository(Protocol):
    """Stored forecast runs (design 7.1). Tenant-scoped; insert-only (I-F6)."""

    def insert_run(self, run: RunRecord) -> None:
        """Write the run and all its rows in the current transaction. Completeness (I-F18) is
        checked again by the database at commit. Raises ``RunAlreadyExists``."""
        ...

    def get_run(self, run_id: UUID) -> RunRecord | None: ...

    def find_run_by_client_request(self, client_request_id: UUID) -> RunRecord | None: ...

    def list_runs(
        self,
        *,
        store_id: UUID | None,
        origin_date: date | None,
        before: tuple[datetime, UUID] | None,
        limit: int,
    ) -> list[RunHeader]:
        """Run headers, newest first."""
        ...

    def get_series(self, forecast_id: UUID) -> tuple[RunHeader, SeriesRecord] | None:
        """One series with points and windows, and its run's header."""
        ...

    def latest_series_ids(self, store_id: UUID, product_id: UUID) -> dict[str, UUID]:
        """Forecast ids by role from the newest run with a produced primary for the product."""
        ...
