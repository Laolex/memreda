"""Naive with an empirical residual distribution (design 4.4.2). A comparator, not a default.

Anchor: the last usable date. The lag for horizon step ``h`` is ``h`` plus the days since that
anchor, so a gap before the origin lengthens every lag (calendar distance, never a count of
usable days).
"""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from memreda.core.random import RandomSource
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.eligibility import TOO_FEW_RESIDUAL_PAIRS, basic_reasons, matrix
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastResult,
    ModelFailure,
)
from memreda.forecasting.domain.models.residual import LagCache, anchored_distribution
from memreda.forecasting.domain.quantiles import unsupported_levels
from memreda.forecasting.domain.series import SeriesProfile, SeriesView


class Naive:
    model_id: ClassVar[str] = "naive"
    version: ClassVar[str] = "1"

    def eligibility(
        self, view: SeriesView, profile: SeriesProfile, horizon: int, cfg: ModelConfig
    ) -> Eligibility:
        reasons = basic_reasons(matrix(cfg)[self.model_id], profile, is_discrete=view.is_discrete)
        anchor = profile.last_usable
        if anchor is not None:
            cache = LagCache(view)
            gap = (view.origin - anchor).days
            for step in range(1, horizon + 1):
                if cache.n_pairs(step + gap) < cfg.residual_min_pairs:
                    reasons.append(f"{TOO_FEW_RESIDUAL_PAIRS}:{step + gap}")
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
        del rng
        anchor = profile.last_usable
        if anchor is None:
            return ModelFailure("ineligible_input", "no usable day")
        gap = (view.origin - anchor).days
        cache = LagCache(view)
        days: list[DayForecast] = []
        pairs_seen: list[int] = []
        for step in range(1, horizon + 1):
            lag = step + gap
            n_pairs = cache.n_pairs(lag)
            if n_pairs < cfg.residual_min_pairs:
                return ModelFailure("ineligible_input", f"{TOO_FEW_RESIDUAL_PAIRS}:{lag}")
            pairs_seen.append(n_pairs)
            days.append(
                DayForecast(
                    view.origin + timedelta(days=step),
                    step,
                    anchored_distribution(view, cache, anchor, lag),
                    {"anchor": anchor.isoformat(), "lag_days": lag, "n_pairs": n_pairs},
                )
            )
        flags = {"weekday_effect_not_modelled"}
        if unsupported_levels(min(pairs_seen)):
            flags.add("tail_levels_extrapolated")
        return ForecastResult(
            tuple(days),
            {
                "anchor_date": anchor.isoformat(),
                "min_pairs_required": cfg.residual_min_pairs,
                "min_pairs_used": min(pairs_seen),
            },
            frozenset(flags),
        )
