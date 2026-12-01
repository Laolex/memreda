"""Static registry of implemented models. A dict, not a plug-in system (design 1.4)."""

from __future__ import annotations

from memreda.forecasting.domain.models.base import ForecastModel
from memreda.forecasting.domain.models.historical_mean import HistoricalMean
from memreda.forecasting.domain.models.naive import Naive
from memreda.forecasting.domain.models.negbin import NegBin
from memreda.forecasting.domain.models.seasonal_naive import SeasonalNaive
from memreda.forecasting.domain.models.tsb_empirical import TsbEmpirical


def default_registry() -> dict[str, ForecastModel]:
    models: tuple[ForecastModel, ...] = (
        SeasonalNaive(),
        HistoricalMean(),
        Naive(),
        NegBin(),
        TsbEmpirical(),
    )
    return {m.model_id: m for m in models}
