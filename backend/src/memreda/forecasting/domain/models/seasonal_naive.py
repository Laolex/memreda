"""Seasonal naive with an empirical residual distribution (design 4.4.2). The baseline model.

Anchor of target ``d``: the same weekday ``7k`` days earlier, with the smallest ``k`` for which
the anchor is not after the origin, then ``k + 1`` and ``k + 2`` if that day is not usable.
A masked anchor is never replaced by a neighbouring day or by another weekday (I-F7). A
target without a usable anchor makes the model ineligible (``missing_seasonal_anchor``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import ClassVar

from memreda.core.random import RandomSource
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.eligibility import (
    MISSING_SEASONAL_ANCHOR,
    TOO_FEW_RESIDUAL_PAIRS,
    basic_reasons,
    matrix,
)
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastResult,
    ModelFailure,
)
from memreda.forecasting.domain.models.residual import LagCache, anchored_distribution
from memreda.forecasting.domain.quantiles import unsupported_levels
from memreda.forecasting.domain.series import SeriesProfile, SeriesView


@dataclass(frozen=True, slots=True)
class _Anchor:
    target: date
    step: int
    anchor: date
    lag: int


def plan_anchors(
    view: SeriesView, horizon: int, cfg: ModelConfig
) -> tuple[list[_Anchor], str | None]:
    """Choose an anchor for every target by calendar date. Second item is a reason if any fails."""
    period = cfg.seasonal_period
    chosen: list[_Anchor] = []
    for step in range(1, horizon + 1):
        target = view.origin + timedelta(days=step)
        first_week = -(-step // period)  # ceil: the smallest k whose anchor is <= origin
        found: _Anchor | None = None
        for weeks in range(first_week, first_week + cfg.seasonal_extra_weeks + 1):
            anchor = target - timedelta(days=period * weeks)
            if anchor < view.window_start:
                break
            if view.value_on(anchor) is not None:
                found = _Anchor(target, step, anchor, period * weeks)
                break
        if found is None:
            return chosen, f"{MISSING_SEASONAL_ANCHOR}:{target.isoformat()}"
        chosen.append(found)
    return chosen, None


class SeasonalNaive:
    model_id: ClassVar[str] = "seasonal_naive"
    version: ClassVar[str] = "1"

    def eligibility(
        self, view: SeriesView, profile: SeriesProfile, horizon: int, cfg: ModelConfig
    ) -> Eligibility:
        reasons = basic_reasons(matrix(cfg)[self.model_id], profile, is_discrete=view.is_discrete)
        anchors, missing = plan_anchors(view, horizon, cfg)
        if missing is not None:
            reasons.append(missing)
        else:
            cache = LagCache(view)
            for lag in sorted({a.lag for a in anchors}):
                if cache.n_pairs(lag) < cfg.residual_min_pairs:
                    reasons.append(f"{TOO_FEW_RESIDUAL_PAIRS}:{lag}")
                    break
        return Eligibility(not reasons, tuple(reasons))

    def forecast(
        self,
        view: SeriesView,
        profile: SeriesProfile,
        horizon: int,
        cfg: ModelConfig,
        rng: RandomSource,
    ) -> ForecastResult | ModelFailure:
        del rng  # deterministic: no sampling
        anchors, missing = plan_anchors(view, horizon, cfg)
        if missing is not None:
            return ModelFailure("ineligible_input", missing)
        cache = LagCache(view)
        days: list[DayForecast] = []
        pairs_seen: list[int] = []
        for plan in anchors:
            n_pairs = cache.n_pairs(plan.lag)
            if n_pairs < cfg.residual_min_pairs:
                return ModelFailure("ineligible_input", f"{TOO_FEW_RESIDUAL_PAIRS}:{plan.lag}")
            pairs_seen.append(n_pairs)
            days.append(
                DayForecast(
                    plan.target,
                    plan.step,
                    anchored_distribution(view, cache, plan.anchor, plan.lag),
                    {"anchor": plan.anchor.isoformat(), "lag_days": plan.lag, "n_pairs": n_pairs},
                )
            )
        flags = set()
        if unsupported_levels(min(pairs_seen)):
            flags.add("tail_levels_extrapolated")
        weeks_back = sorted({a.lag // cfg.seasonal_period for a in anchors})
        return ForecastResult(
            tuple(days),
            {
                "period_days": cfg.seasonal_period,
                "min_pairs_required": cfg.residual_min_pairs,
                "min_pairs_used": min(pairs_seen),
                "weeks_back_used": weeks_back,
            },
            frozenset(flags),
        )
