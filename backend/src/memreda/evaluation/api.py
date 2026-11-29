"""Public interface of the evaluation module (framework-free, ADR 0006).

Pure scoring of forecasts against actuals. This module never writes to forecasting tables and
never imports ingestion or catalog: the application layer supplies history as ``DayInput``.
"""

from __future__ import annotations

from memreda.evaluation.domain.bootstrap import (
    DEFAULT_RESAMPLES,
    BootstrapResult,
    SeriesLossPath,
    bootstrap_comparison,
)
from memreda.evaluation.domain.compare import Comparison, compare_models
from memreda.evaluation.domain.evidence import (
    NOTICE_L_E1,
    NOTICE_L_E2,
    EvidenceClass,
    EvidenceHeader,
    EvidenceNotice,
    class_a_header,
    class_b_header,
)
from memreda.evaluation.domain.metrics import (
    HORIZON_BUCKETS,
    MIN_SCORED_POINTS,
    GroupReport,
    Metric,
    MetricBlock,
    ScoredTarget,
    Withheld,
    group_report,
    horizon_bucket,
    mase_scale,
    mean_pinball,
    metric_block,
    pinball,
    wilson_interval,
)
from memreda.evaluation.domain.report import (
    BacktestReport,
    ClassAReport,
    build_class_a_report,
    build_report,
)
from memreda.evaluation.domain.rolling import (
    FoldData,
    FoldRecord,
    RollingResult,
    evaluate_folds,
    evaluate_series,
    rolling_origins,
)
from memreda.evaluation.domain.strata import HEADLINE, Stratum, StratumCounts, stratum_of

__all__ = [
    "DEFAULT_RESAMPLES",
    "HEADLINE",
    "HORIZON_BUCKETS",
    "MIN_SCORED_POINTS",
    "NOTICE_L_E1",
    "NOTICE_L_E2",
    "BacktestReport",
    "BootstrapResult",
    "ClassAReport",
    "Comparison",
    "EvidenceClass",
    "EvidenceHeader",
    "EvidenceNotice",
    "FoldData",
    "FoldRecord",
    "GroupReport",
    "Metric",
    "MetricBlock",
    "RollingResult",
    "ScoredTarget",
    "SeriesLossPath",
    "Stratum",
    "StratumCounts",
    "Withheld",
    "bootstrap_comparison",
    "build_class_a_report",
    "build_report",
    "class_a_header",
    "class_b_header",
    "compare_models",
    "evaluate_folds",
    "evaluate_series",
    "group_report",
    "horizon_bucket",
    "mase_scale",
    "mean_pinball",
    "metric_block",
    "pinball",
    "rolling_origins",
    "stratum_of",
    "wilson_interval",
]
