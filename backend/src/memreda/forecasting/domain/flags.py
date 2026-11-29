"""Quality flag catalogue: stable codes, severities and plain-language text (R21).

This is the single source of wording for the API and the UI, so it is tested once.
Severities: ``info`` (context), ``caution`` (read with care), ``degraded`` (the forecast
rests on a weaker basis than normal; every consumer must show it).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Severity(StrEnum):
    INFO = "info"
    CAUTION = "caution"
    DEGRADED = "degraded"


@dataclass(frozen=True, slots=True)
class FlagInfo:
    code: str
    severity: Severity
    text: str


_FLAG_LIST = (
    FlagInfo(
        "params_default_unvalidated",
        Severity.CAUTION,
        "Model settings are initial defaults. No backtest on identified data supports them yet.",
    ),
    FlagInfo(
        "censored_days_excluded",
        Severity.INFO,
        "Days with a zero stock count were left out, because sales on those days "
        "understate demand.",
    ),
    FlagInfo(
        "stockouts_undetectable",
        Severity.CAUTION,
        "Most days have no stock count, so stockouts cannot be detected. "
        "Sales may understate demand.",
    ),
    FlagInfo("recent_gap", Severity.CAUTION, "Some of the last 7 days have no usable data."),
    FlagInfo(
        "leading_days_masked",
        Severity.CAUTION,
        "Zero-sales days before the product's first recorded sale or stock count were left "
        "out. The date the product started selling is not known.",
    ),
    FlagInfo(
        "exposure_unestablished",
        Severity.CAUTION,
        "When the product started selling is not known, so early zero days were treated as "
        "possibly not for sale.",
    ),
    FlagInfo(
        "exposure_window_only",
        Severity.DEGRADED,
        "Only the data window was searched for the product's first sale, so earlier history "
        "may have been wrongly left out.",
    ),
    FlagInfo("short_history", Severity.DEGRADED, "Fewer than 28 usable days of history."),
    FlagInfo("few_demand_events", Severity.DEGRADED, "Fewer than 10 days with sales."),
    FlagInfo(
        "fallback_used",
        Severity.DEGRADED,
        "The requested model could not be used, so another model produced this forecast.",
    ),
    FlagInfo(
        "possibly_discontinued",
        Severity.CAUTION,
        "The last sale was long ago compared with this product's usual selling pattern.",
    ),
    FlagInfo(
        "intermittent_demand",
        Severity.INFO,
        "This product sells on only some days, so daily forecasts are wide and lumpy.",
    ),
    FlagInfo(
        "tail_levels_extrapolated",
        Severity.CAUTION,
        "The outermost intervals reach beyond what this much data supports.",
    ),
    FlagInfo(
        "size_support_limited",
        Severity.CAUTION,
        "Upper quantiles cannot exceed the largest sale size seen in the data.",
    ),
    FlagInfo(
        "weekday_groups_disabled",
        Severity.INFO,
        "There was too little data to estimate each weekday separately.",
    ),
    FlagInfo(
        "weekday_effect_not_modelled", Severity.INFO, "This model does not distinguish weekdays."
    ),
    FlagInfo(
        "dispersion_clipped",
        Severity.CAUTION,
        "The day-to-day variability estimate hit its upper limit.",
    ),
    FlagInfo(
        "underdispersed_clamped",
        Severity.CAUTION,
        "Sales varied less than a random-count model expects, so variability was set to the "
        "model's minimum.",
    ),
    FlagInfo(
        "dispersion_uncertainty_ignored",
        Severity.INFO,
        "Uncertainty in the variability estimate itself is not included in the intervals.",
    ),
    FlagInfo(
        "parameter_uncertainty_ignored",
        Severity.CAUTION,
        "Uncertainty in the model's estimated level is not included, "
        "so intervals may be too narrow.",
    ),
    FlagInfo(
        "poisson_gamma_limit",
        Severity.INFO,
        "Sales varied about as much as pure chance, so a simpler count model was used.",
    ),
    FlagInfo(
        "baseline_unavailable",
        Severity.CAUTION,
        "No simpler reference forecast could be produced, so there is nothing to compare "
        "this forecast with.",
    ),
    FlagInfo(
        "window_mc",
        Severity.INFO,
        "Multi-day totals come from simulation, so tail values carry sampling noise.",
    ),
)

FLAGS: dict[str, FlagInfo] = {f.code: f for f in _FLAG_LIST}
if len(FLAGS) != len(_FLAG_LIST):
    raise ValueError("duplicate flag code")


def severity_of(code: str) -> Severity:
    return FLAGS[code].severity


def is_degraded(codes: frozenset[str] | set[str] | tuple[str, ...]) -> bool:
    return any(FLAGS[c].severity is Severity.DEGRADED for c in codes)


def flag_text(code: str) -> str:
    return FLAGS[code].text
