"""Rolling-origin evaluation of one series (design 6.1; I-E1, I-E3, I-E4, I-E5, I-E9, I-E11).

The core, ``evaluate_folds``, scores one series at several origins. Each fold brings its own
training days, its own actuals and its own exposure evidence, so the evidence classes differ
only in how folds are built:

* **Class A** (``evaluate_series``): one read of history. For origin ``t_k`` the training series
  is the **prefix** of that read with ``business_date <= t_k``: later dates are cut off the list,
  not hidden by a flag, so a fold cannot see them (I-E5). Actuals come from the same read.
  Optimistic with respect to knowledge time (ADR 0008, L-E1).
* **Class B** (the backtest service): each fold's training days are read as known at that
  fold's own knowledge time, and its actuals at a later, mature knowledge time.

Targets ``t_k + 1 .. t_k + H`` all lie after every training date (I-E1). Models are scored
exactly as generation runs them (``eligibility`` first, then ``run_model``). A model that is
ineligible, or whose series fails a data gate, at an origin is *counted*, never dropped silently
and never scored as zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from fractions import Fraction
from itertools import pairwise

from memreda.core.random import RandomSource
from memreda.evaluation.domain.metrics import ScoredTarget, mase_scale
from memreda.evaluation.domain.strata import Stratum, stratum_of
from memreda.forecasting.api import (
    DayInput,
    ExposureBasis,
    ExposureEvidence,
    ForecastConfig,
    ForecastModel,
    ForecastResult,
    ModelConfig,
    ModelFailure,
    RejectedInput,
    TrainingSeries,
    all_history_exposure,
    build_series,
    evaluate_gates,
    profile_series,
    run_model,
    unsupported_input_result,
    window_only_exposure,
)

REASON_PREFIX_GATE = "gate"
REASON_PREFIX_INELIGIBLE = "ineligible"
REASON_PREFIX_FAILED = "failed"


@dataclass(frozen=True, slots=True)
class FoldRecord:
    origin: date
    evaluated: bool
    gate_reason: str | None = None  # why no model could run at this origin


@dataclass(frozen=True, slots=True)
class RollingResult:
    series_key: str
    targets: tuple[ScoredTarget, ...]
    folds: tuple[FoldRecord, ...]
    # model -> reason -> number of origins where the model produced nothing
    unavailable: Mapping[str, Mapping[str, int]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FoldData:
    """Everything one fold may use. ``training`` ends on ``origin``; ``actuals`` holds at least
    every target date. Nothing in ``training`` or ``exposure`` may come from after the origin."""

    origin: date
    training: Sequence[DayInput]
    actuals: Mapping[date, DayInput]
    exposure: ExposureEvidence


def rolling_origins(
    first_date: date, last_date: date, *, horizon: int, spacing: int, n_origins: int
) -> list[date]:
    """Strictly increasing origins, the last one ``horizon`` days before the end of the data."""
    if horizon < 1 or spacing < 1 or n_origins < 1:
        raise ValueError("horizon, spacing and n_origins must be at least 1")
    newest = last_date - timedelta(days=horizon)
    chosen = [newest - timedelta(days=spacing * k) for k in range(n_origins)]
    return sorted(o for o in chosen if o >= first_date)


def _check_calendar(days: Sequence[DayInput]) -> None:
    if not days:
        raise ValueError("a rolling evaluation needs history")
    for previous, day in pairwise(days):
        if day.date != previous.date + timedelta(days=1):
            raise ValueError(
                "history must be consecutive dates (a gap is a status, not an absence)"
            )


def evaluate_series(
    full_days: Sequence[DayInput],
    *,
    series_key: str,
    base_unit: str,
    is_discrete: bool,
    origins: Sequence[date],
    horizon: int,
    models: Sequence[str],
    registry: Mapping[str, ForecastModel],
    forecast_cfg: ForecastConfig,
    model_cfg: ModelConfig,
    rng: RandomSource,
    first_evidence: tuple[date | None, date | None] | None = None,
) -> RollingResult:
    """Class A: every fold is a prefix of one read of history.

    ``first_evidence`` is ``(first positive sale, first positive stock count)`` over all history
    as of the read's knowledge time. When given, each fold uses it cut at its own origin
    (``all_history`` basis); otherwise each fold searches its own prefix (``window_only``).
    """
    _check_calendar(full_days)
    first, last = full_days[0].date, full_days[-1].date
    by_date = {d.date: d for d in full_days}
    folds: list[FoldData] = []
    for origin in origins:
        if not first <= origin or origin + timedelta(days=horizon) > last:
            raise ValueError("every target day must lie inside the data (origin + horizon <= end)")
        end = (origin - first).days + 1
        start = max(0, end - forecast_cfg.window_days)
        prefix = list(full_days[start:end])  # cuts off every later date (I-E5)
        exposure = (
            window_only_exposure(prefix)
            if first_evidence is None
            else all_history_exposure(first_evidence[0], first_evidence[1], origin)
        )
        folds.append(FoldData(origin, prefix, by_date, exposure))
    return evaluate_folds(
        folds,
        series_key=series_key,
        base_unit=base_unit,
        is_discrete=is_discrete,
        horizon=horizon,
        models=models,
        registry=registry,
        forecast_cfg=forecast_cfg,
        model_cfg=model_cfg,
        rng=rng,
    )


def evaluate_folds(
    folds: Sequence[FoldData],
    *,
    series_key: str,
    base_unit: str,
    is_discrete: bool,
    horizon: int,
    models: Sequence[str],
    registry: Mapping[str, ForecastModel],
    forecast_cfg: ForecastConfig,
    model_cfg: ModelConfig,
    rng: RandomSource,
) -> RollingResult:
    origins = [f.origin for f in folds]
    if origins != sorted(set(origins)):
        raise ValueError("origins must be strictly increasing (I-E1)")
    model_cfg = replace(model_cfg, windows=False)  # folds score daily marginals only
    targets: list[ScoredTarget] = []
    records: list[FoldRecord] = []
    unavailable: dict[str, dict[str, int]] = {m: defaultdict(int) for m in models}
    for fold in folds:
        origin = fold.origin
        if (
            fold.exposure.first_evidence_date is not None
            and fold.exposure.first_evidence_date > origin
        ):
            raise ValueError("exposure evidence of a fold cannot lie after its origin (I-F1)")
        missing = [
            origin + timedelta(days=h)
            for h in range(1, horizon + 1)
            if origin + timedelta(days=h) not in fold.actuals
        ]
        if missing:
            raise ValueError(f"the actuals of a fold must cover every target date: {missing[0]}")
        built = build_series(
            fold.training,
            origin=origin,
            base_unit=base_unit,
            is_discrete=is_discrete,
            exposure=fold.exposure,
            config=forecast_cfg,
        )
        if isinstance(built, RejectedInput):
            rejected = unsupported_input_result(built).reason
            _reject(records, unavailable, models, origin, rejected.value if rejected else "unknown")
            continue
        series: TrainingSeries = built
        profile = profile_series(series, forecast_cfg)
        gate = evaluate_gates(profile, forecast_cfg)
        if gate.reason is not None:
            _reject(records, unavailable, models, origin, gate.reason.value)
            continue
        records.append(FoldRecord(origin, True))

        view = series.view()
        scale, scale_reason = mase_scale(view.lag_pairs(7), profile.series_class.value)
        for model_id in models:
            model = registry[model_id]
            verdict = model.eligibility(view, profile, horizon, model_cfg)
            if not verdict.eligible:
                for reason in verdict.reasons:
                    unavailable[model_id][f"{REASON_PREFIX_INELIGIBLE}:{reason}"] += 1
                continue
            result = run_model(
                model,
                view,
                profile,
                horizon,
                model_cfg,
                rng.spawn("eval", series_key, origin.isoformat(), model_id),
            )
            if isinstance(result, ModelFailure):
                unavailable[model_id][f"{REASON_PREFIX_FAILED}:{result.code}"] += 1
                continue
            if not isinstance(result, ForecastResult):
                raise TypeError("a model returned neither a result nor a typed failure")
            for day in result.days:
                actual_day = fold.actuals[day.target_date]
                stratum = stratum_of(actual_day.status, actual_day.censoring)
                actual = (
                    None
                    if stratum is Stratum.MISSING or actual_day.quantity is None
                    else Fraction(actual_day.quantity)
                )
                targets.append(
                    ScoredTarget(
                        model_id=model_id,
                        series_key=series_key,
                        origin=origin,
                        target_date=day.target_date,
                        horizon_step=day.horizon_step,
                        stratum=stratum,
                        series_class=profile.series_class.value,
                        actual=actual,
                        quantiles=tuple(Fraction(q) for q in day.quantiles()),
                        mean=day.distribution.mean_exact(),
                        mase_scale=scale,
                        mase_scale_reason=scale_reason,
                    )
                )
    return RollingResult(
        series_key, tuple(targets), tuple(records), {m: dict(r) for m, r in unavailable.items()}
    )


def _reject(
    folds: list[FoldRecord],
    unavailable: dict[str, dict[str, int]],
    models: Sequence[str],
    origin: date,
    reason: str,
) -> None:
    folds.append(FoldRecord(origin, False, reason))
    for model_id in models:
        unavailable[model_id][f"{REASON_PREFIX_GATE}:{reason}"] += 1


__all__ = [
    "ExposureBasis",
    "FoldData",
    "FoldRecord",
    "RollingResult",
    "evaluate_folds",
    "evaluate_series",
    "rolling_origins",
]
