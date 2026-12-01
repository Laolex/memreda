"""The model eligibility matrix as data (design 4.3; R8.2; I-F11).

The data gates G0 to G5 (``gates.py``) run first and apply to every model. This module is
the *structural* eligibility of one model on a series that passed them. Rows come from
``ModelConfig``, so thresholds are recorded in the config hash. Model-specific checks that
need the series itself (residual pairs, seasonal anchors) live with the model and use the
reason codes below.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.series import SeriesProfile

UNIT_NOT_SUPPORTED = "unit_not_supported"
TOO_FEW_USABLE_DAYS = "too_few_usable_days"
TOO_FEW_POSITIVE_DAYS = "too_few_positive_days"
STALE_FOR_MODEL = "stale_for_model"
LOW_USABLE_FRACTION = "low_usable_fraction"
TOO_FEW_RESIDUAL_PAIRS = "too_few_residual_pairs"  # suffixed with ":<lag>"
MISSING_SEASONAL_ANCHOR = "missing_seasonal_anchor"  # suffixed with ":<target date>"


@dataclass(frozen=True, slots=True)
class MatrixRow:
    model_id: str
    discrete_only: bool
    min_usable: int
    min_positive: int
    last_usable_within_days: int
    min_usable_fraction: Fraction
    needs_residual_pairs: bool
    needs_seasonal_anchor: bool
    roles: tuple[str, ...]


def matrix(cfg: ModelConfig) -> dict[str, MatrixRow]:
    """One row per implemented model (design 4.3)."""
    rows = (
        MatrixRow(
            "seasonal_naive",
            False,
            cfg.seasonal_naive_min_usable,
            cfg.seasonal_naive_min_positive,
            cfg.seasonal_naive_last_usable_within,
            cfg.min_usable_fraction,
            True,
            True,
            ("primary", "baseline"),
        ),
        MatrixRow(
            "historical_mean",
            False,
            cfg.historical_mean_min_usable,
            cfg.historical_mean_min_positive,
            cfg.historical_mean_last_usable_within,
            cfg.min_usable_fraction,
            False,
            False,
            ("primary", "baseline"),
        ),
        MatrixRow(
            "naive",
            False,
            cfg.naive_min_usable,
            cfg.naive_min_positive,
            cfg.naive_last_usable_within,
            cfg.min_usable_fraction,
            True,
            False,
            ("comparator", "baseline"),
        ),
        MatrixRow(
            "negbin",
            True,
            cfg.negbin_min_usable,
            cfg.negbin_min_positive,
            cfg.negbin_last_usable_within,
            cfg.min_usable_fraction,
            False,
            False,
            ("primary",),
        ),
        MatrixRow(
            "tsb_empirical",
            False,
            cfg.tsb_min_usable,
            cfg.tsb_min_positive,
            cfg.tsb_last_usable_within,
            cfg.min_usable_fraction,
            False,
            False,
            ("primary",),
        ),
    )
    return {row.model_id: row for row in rows}


def basic_reasons(row: MatrixRow, profile: SeriesProfile, *, is_discrete: bool) -> list[str]:
    """Every unmet data-profile condition of the row, in a stable order."""
    reasons: list[str] = []
    if row.discrete_only and not is_discrete:
        reasons.append(UNIT_NOT_SUPPORTED)
    if profile.n_usable < row.min_usable:
        reasons.append(TOO_FEW_USABLE_DAYS)
    if profile.n_positive < row.min_positive:
        reasons.append(TOO_FEW_POSITIVE_DAYS)
    last = profile.last_usable
    if last is None or (profile.origin - last).days >= row.last_usable_within_days:
        reasons.append(STALE_FOR_MODEL)
    if profile.span > 0 and Fraction(profile.n_usable, profile.span) < row.min_usable_fraction:
        reasons.append(LOW_USABLE_FRACTION)
    return reasons
