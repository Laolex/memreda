"""Gate ladder and outcome taxonomy (design 3.4, R21; I-F21).

Gates run before any model. The first gate that holds is the ``reason_code``; every
condition that holds is stored in ``contributing_conditions``, so a reader can see an
overlap (for example a series that is both stale and short). A product that fails a gate
is *unknown demand*: it is never forecast as zero and never dropped from a run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction

from memreda.forecasting.domain.config import ForecastConfig
from memreda.forecasting.domain.series import (
    RejectedInput,
    SeriesProfile,
)


class Outcome(StrEnum):
    PRODUCED = "produced"
    NOT_PRODUCED = "not_produced"


class ReasonCode(StrEnum):
    UNSUPPORTED_INPUT = "unsupported_input"  # G0
    COLD_START = "cold_start"  # G1
    STALE_HISTORY = "stale_history"  # G2
    CENSORED_HISTORY = "censored_history"  # G3
    INSUFFICIENT_HISTORY = "insufficient_history"  # G4
    NO_DEMAND_OBSERVED = "no_demand_observed"  # G5
    MODEL_INELIGIBLE = "model_ineligible"  # M1 (task 4)
    MODEL_FAILURE = "model_failure"  # M2 (task 4)


# Plain-language wording, the single source for the API and UI (R21.5). A product that is not
# forecast is *unknown demand*: none of these texts may be read as "zero demand".
REASON_TEXT: dict[ReasonCode, str] = {
    ReasonCode.UNSUPPORTED_INPUT: (
        "The data breaks the data contract, for example a negative quantity or a fraction for "
        "a unit that is sold whole. Correct the source data and import it again."
    ),
    ReasonCode.COLD_START: (
        "Fewer than 14 days of history exist. A new product and newly imported data look the "
        "same, so no forecast is made."
    ),
    ReasonCode.STALE_HISTORY: "There is no data at all in the last 7 days before the origin.",
    ReasonCode.CENSORED_HISTORY: (
        "Enough days exist, but days with a zero stock count were left out because sales on "
        "them understate demand, and too little remains to forecast from."
    ),
    ReasonCode.INSUFFICIENT_HISTORY: (
        "Too few usable days, or too many missing days, to forecast from."
    ),
    ReasonCode.NO_DEMAND_OBSERVED: (
        "No sales were recorded on any usable day. This is not the same as zero demand, so "
        "no forecast is made."
    ),
    ReasonCode.MODEL_INELIGIBLE: "No available model can forecast this product from its data.",
    ReasonCode.MODEL_FAILURE: (
        "Every model that could run failed. Quote the run's content hash when reporting this."
    ),
}


# Gate order is the precedence order. M1 and M2 come after the data gates.
GATE_ORDER: tuple[ReasonCode, ...] = (
    ReasonCode.UNSUPPORTED_INPUT,
    ReasonCode.COLD_START,
    ReasonCode.STALE_HISTORY,
    ReasonCode.CENSORED_HISTORY,
    ReasonCode.INSUFFICIENT_HISTORY,
    ReasonCode.NO_DEMAND_OBSERVED,
)

DETAIL_TOO_FEW_USABLE_DAYS = "too_few_usable_days"
DETAIL_LOW_USABLE_FRACTION = "low_usable_fraction"


@dataclass(frozen=True, slots=True)
class GateResult:
    """``reason`` is ``None`` when every data gate passed (models may run)."""

    reason: ReasonCode | None
    contributing: tuple[str, ...] = ()
    detail: dict[str, object] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.reason is None


def unsupported_input_result(rejected: RejectedInput) -> GateResult:
    return GateResult(
        ReasonCode.UNSUPPORTED_INPUT,
        tuple(f"{ReasonCode.UNSUPPORTED_INPUT.value}:{c}" for c in rejected.codes),
        {"codes": list(rejected.codes), "first_date": rejected.first_date.isoformat()},
    )


def evaluate_gates(profile: SeriesProfile, config: ForecastConfig) -> GateResult:
    """Gates G1 to G5 on a built series (G0 is ``unsupported_input_result``)."""
    held: dict[ReasonCode, list[str]] = {}
    detail: dict[str, object] = {}
    span, n_usable, n_known = profile.span, profile.n_usable, profile.n_known

    # G1: not enough calendar history. A new SKU and newly imported data look the same.
    if span < config.min_span_days:
        held[ReasonCode.COLD_START] = [ReasonCode.COLD_START.value]
        detail["span_days"] = span
        detail["min_span_days"] = config.min_span_days

    # G2: no known day among the most recent days.
    if profile.recent_known == 0:
        held[ReasonCode.STALE_HISTORY] = [ReasonCode.STALE_HISTORY.value]
        detail["recent_days"] = profile.recent_days

    # The shortfall G4 would report, computed on usable days only.
    shortfall: list[str] = []
    if n_usable < config.min_usable_days:
        shortfall.append(DETAIL_TOO_FEW_USABLE_DAYS)
    if span > 0 and Fraction(n_usable, span) < config.min_usable_fraction:
        shortfall.append(DETAIL_LOW_USABLE_FRACTION)
    recent_unusable = profile.recent_known > 0 and profile.recent_usable == 0

    # G3: counterfactual. Would the series have passed G4 had censored days been usable?
    # If so, stockout exclusion is the binding cause.
    would_pass_with_censored = (
        n_known >= config.min_usable_days
        and span > 0
        and Fraction(n_known, span) >= config.min_usable_fraction
    )
    if profile.n_censored > 0 and would_pass_with_censored and (shortfall or recent_unusable):
        held[ReasonCode.CENSORED_HISTORY] = [ReasonCode.CENSORED_HISTORY.value]
        detail["n_censored"] = profile.n_censored
        detail["n_usable"] = n_usable
        detail["n_known"] = n_known

    # G4: too few usable days or too many gaps.
    if shortfall and span >= config.min_span_days:
        held[ReasonCode.INSUFFICIENT_HISTORY] = [
            f"{ReasonCode.INSUFFICIENT_HISTORY.value}:{code}" for code in shortfall
        ]
        detail["usable_days"] = n_usable
        detail["min_usable_days"] = config.min_usable_days
        detail["span_days"] = span

    # G5: enough usable days, none with sales. This is not a forecast of zero demand.
    if n_usable >= config.min_usable_days and profile.n_positive == 0:
        held[ReasonCode.NO_DEMAND_OBSERVED] = [ReasonCode.NO_DEMAND_OBSERVED.value]
        detail["usable_days"] = n_usable

    if not held:
        return GateResult(None)
    first = next(code for code in GATE_ORDER if code in held)
    contributing = tuple(c for code in GATE_ORDER if code in held for c in held[code])
    return GateResult(first, contributing, detail)
