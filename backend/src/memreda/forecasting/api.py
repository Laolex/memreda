"""Public interface of the forecasting module (framework-free, ADR 0006).

The application layer adapts the daily-sales read into ``DayInput`` values and calls these
functions. Nothing here imports ingestion or catalog.
"""

from __future__ import annotations

from memreda.forecasting.domain.config import (
    MAX_HORIZON_DAYS,
    QUANTILE_GRID_ID,
    QUANTILE_LEVELS,
    ForecastConfig,
    ModelConfig,
    PreExposurePolicy,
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
    config_sha256,
    content_sha256,
    input_sha256,
    output_sha256,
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
    SLICE_V0,
    AttemptStatus,
    ChainEntry,
    Policy,
    Role,
    RoleResult,
    SeriesForecast,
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
    "SLICE_V0",
    "AttemptStatus",
    "BetaNegativeBinomial",
    "Censoring",
    "ChainEntry",
    "DayForecast",
    "DayInput",
    "DayState",
    "Eligibility",
    "Empirical",
    "ExposureBasis",
    "ExposureEvidence",
    "FlagInfo",
    "ForecastConfig",
    "ForecastModel",
    "ForecastResult",
    "GammaPoissonNB",
    "GateResult",
    "InputStatus",
    "ModelConfig",
    "ModelFailure",
    "Outcome",
    "Policy",
    "PreExposurePolicy",
    "ReasonCode",
    "RejectedInput",
    "Role",
    "RoleResult",
    "SeriesClass",
    "SeriesContractError",
    "SeriesForecast",
    "SeriesProfile",
    "SeriesView",
    "Severity",
    "TrainingSeries",
    "WindowDistribution",
    "ZeroInflatedEmpirical",
    "all_history_exposure",
    "build_series",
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
    "run_model",
    "unsupported_input_result",
    "validate_result",
    "window_only_exposure",
]
