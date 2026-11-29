"""Historical mean reference (design 4.4.3): the empirical distribution of recent usable days.

The sample is the usable values on the calendar days ``[origin - L + 1, origin]``. Every
horizon step has the same predictive distribution. It has no weekday effect and no level
uncertainty: it is a reference, not a claim of good intervals.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import ClassVar

from memreda.core.random import RandomSource
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.eligibility import TOO_FEW_USABLE_DAYS, basic_reasons, matrix
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastResult,
    ModelFailure,
)
from memreda.forecasting.domain.quantiles import unsupported_levels
from memreda.forecasting.domain.series import SeriesProfile, SeriesView


class HistoricalMean:
    model_id: ClassVar[str] = "historical_mean"
    version: ClassVar[str] = "1"

    @staticmethod
    def _sample(view: SeriesView, cfg: ModelConfig) -> list[Decimal]:
        first = view.origin - timedelta(days=cfg.historical_mean_window_days - 1)
        return [value for day, value in view.usable() if day >= first]

    def eligibility(
        self, view: SeriesView, profile: SeriesProfile, horizon: int, cfg: ModelConfig
    ) -> Eligibility:
        reasons = basic_reasons(matrix(cfg)[self.model_id], profile, is_discrete=view.is_discrete)
        # the recent sample, not only the whole series, must be large enough
        if (
            TOO_FEW_USABLE_DAYS not in reasons
            and len(self._sample(view, cfg)) < cfg.historical_mean_min_usable
        ):
            reasons.append(TOO_FEW_USABLE_DAYS)
        return Eligibility(not reasons, tuple(reasons))

    def forecast(
        self,
        view: SeriesView,
        profile: SeriesProfile,
        horizon: int,
        cfg: ModelConfig,
        rng: RandomSource,
    ) -> ForecastResult | ModelFailure:
        del rng, profile
        sample = self._sample(view, cfg)
        if not sample:
            return ModelFailure("empty_sample", "no usable day in the sample window")
        distribution = Empirical.from_samples(sample)
        days = tuple(
            DayForecast(
                view.origin + timedelta(days=step),
                step,
                distribution,
                {"sample_days": cfg.historical_mean_window_days, "n_pairs": len(sample)},
            )
            for step in range(1, horizon + 1)
        )
        flags = {"weekday_effect_not_modelled"}
        if unsupported_levels(len(sample)):
            flags.add("tail_levels_extrapolated")
        return ForecastResult(
            days,
            {"sample_window_days": cfg.historical_mean_window_days, "sample_size": len(sample)},
            frozenset(flags),
        )
