"""Class A rolling-origin evaluation of one series (I-E1, I-E3, I-E4, I-E5, I-E9).

All data is synthetic. The leakage tests rewrite everything after an origin and require the
fold's forecasts to be unchanged.
"""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction
from itertools import pairwise
from typing import Any

import pytest

from memreda.core.random import CounterRandom
from memreda.evaluation.domain.rolling import RollingResult, evaluate_series, rolling_origins
from memreda.evaluation.domain.strata import Stratum
from memreda.forecasting.api import (
    ForecastConfig,
    ForecastResult,
    ModelConfig,
    ModelFailure,
    default_registry,
    profile_series,
)
from memreda.forecasting.domain.models.historical_mean import HistoricalMean
from tests.fixtures.synthetic.forecasting import (
    ORIGIN,
    build,
    days_from_tokens,
    noisy_weekly_tokens,
    weekly_tokens,
)

MODELS = ("seasonal_naive", "historical_mean", "naive")
HORIZON = 14


def origin_at(offset_from_end: int) -> date:
    return ORIGIN - timedelta(days=offset_from_end)


def run(
    tokens: list[Any],
    offsets: list[int],
    *,
    horizon: int = HORIZON,
    models: tuple[str, ...] = MODELS,
    cfg: ForecastConfig | None = None,
    seed: int = 1,
) -> RollingResult:
    return evaluate_series(
        days_from_tokens(tokens, ORIGIN),
        series_key="s1",
        base_unit="each",
        is_discrete=True,
        origins=sorted(origin_at(o) for o in offsets),
        horizon=horizon,
        models=models,
        registry=default_registry(),
        forecast_cfg=cfg or ForecastConfig(),
        model_cfg=ModelConfig(),
        rng=CounterRandom(seed),
    )


def fold_forecasts(result: RollingResult, origin: date) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for t in result.targets:
        if t.origin == origin:
            out.setdefault(t.model_id, []).append((t.target_date, t.quantiles, t.mean))
    return out


def perturb_after(tokens: list[Any], offset: int) -> list[Any]:
    """Rewrite every day after the origin (``offset`` days before the end) with junk."""
    junk: list[Any] = [9999, "m", ("c", 777), "z", 0, ("cm",), 31]
    keep = len(tokens) - offset
    return [*tokens[:keep], *[junk[i % len(junk)] for i in range(offset)]]


# ---------------------------------------------------------------- choosing origins
def test_origins_are_spaced_strictly_increasing_and_end_a_horizon_before_the_data() -> None:
    first, last = date(2026, 1, 1), date(2026, 3, 1)
    got = rolling_origins(first, last, horizon=14, spacing=7, n_origins=4)
    assert got == [last - timedelta(days=14 + 7 * k) for k in (3, 2, 1, 0)]
    assert got == sorted(set(got))
    assert all(b - a == timedelta(days=7) for a, b in pairwise(got))
    assert got[-1] + timedelta(days=14) == last


def test_origins_before_the_first_date_are_dropped_not_clamped() -> None:
    first, last = date(2026, 2, 20), date(2026, 3, 1)
    assert rolling_origins(first, last, horizon=7, spacing=7, n_origins=5) == [date(2026, 2, 22)]
    assert rolling_origins(first, last, horizon=30, spacing=7, n_origins=3) == []


@pytest.mark.parametrize("bad", [(0, 7, 1), (7, 0, 1), (7, 7, 0)])
def test_origin_arguments_must_be_positive(bad: tuple[int, int, int]) -> None:
    horizon, spacing, n = bad
    with pytest.raises(ValueError, match="at least 1"):
        rolling_origins(
            date(2026, 1, 1), date(2026, 3, 1), horizon=horizon, spacing=spacing, n_origins=n
        )


# ---------------------------------------------------------------- no leakage (I-E5, I-F1)
@pytest.mark.invariant("I-E5")
@pytest.mark.invariant("I-F1")
@pytest.mark.parametrize("offset", [14, 21, 30, 45])
def test_rewriting_everything_after_an_origin_leaves_that_folds_forecasts_unchanged(
    offset: int,
) -> None:
    tokens = noisy_weekly_tokens(120, seed=4)
    corrupted = perturb_after(tokens, offset)
    assert corrupted != tokens
    origin = origin_at(offset)
    clean = run(tokens, [offset])
    dirty = run(corrupted, [offset])
    assert fold_forecasts(clean, origin) == fold_forecasts(dirty, origin)
    assert set(fold_forecasts(clean, origin)) == set(MODELS)  # every model really was scored
    # the perturbation was effective: the actuals the targets are scored against did change
    assert [t.actual for t in clean.targets] != [t.actual for t in dirty.targets]


@pytest.mark.invariant("I-E5")
def test_each_fold_in_a_multi_origin_run_ignores_data_after_its_own_origin() -> None:
    tokens = noisy_weekly_tokens(150, seed=9)
    offsets = [14, 21, 28, 35, 42]
    together = run(tokens, offsets)
    for offset in offsets:
        alone = run(perturb_after(tokens, offset), [offset])
        origin = origin_at(offset)
        assert fold_forecasts(together, origin) == fold_forecasts(alone, origin)


@pytest.mark.invariant("I-F1")
def test_a_fold_equals_the_pure_forecast_of_the_truncated_history() -> None:
    """An independent route: build the truncated series directly and run the model on it."""
    tokens = noisy_weekly_tokens(100, seed=2)
    offset = 21
    origin = origin_at(offset)
    result = run(tokens, [offset], models=("historical_mean",))
    series = build(tokens[: len(tokens) - offset], origin=origin)
    profile = profile_series(series, ForecastConfig())
    direct = HistoricalMean().forecast(
        series.view(), profile, HORIZON, ModelConfig(), CounterRandom(1)
    )
    assert isinstance(direct, ForecastResult)
    got = [(t.target_date, t.quantiles, t.mean) for t in result.targets]
    want = [
        (d.target_date, tuple(Fraction(q) for q in d.quantiles()), d.distribution.mean_exact())
        for d in direct.days
    ]
    assert got == want


@pytest.mark.invariant("I-F1")
def test_the_first_sale_after_an_origin_is_never_used_as_exposure_evidence() -> None:
    """Covered zeros, then sales: at an early origin nothing is known about the later sales."""
    tokens: list[Any] = ["z"] * 60 + weekly_tokens(100)[60:]
    early, late = 70, 14  # day index 29 (inside the zeros) and day index 85 (25 sale days seen)
    result = run(tokens, [early, late])
    folds = {f.origin: f for f in result.folds}
    assert folds[origin_at(early)].evaluated is False
    assert folds[origin_at(early)].gate_reason == "no_demand_observed"
    assert folds[origin_at(late)].evaluated is True
    # the early fold, with no sales yet seen, produced no forecast and consumed no later data
    assert {t.origin for t in result.targets} == {origin_at(late)}


# ---------------------------------------------------------------- ordering (I-E1)
@pytest.mark.invariant("I-E1")
def test_every_target_lies_after_its_origin_and_inside_the_data() -> None:
    tokens = noisy_weekly_tokens(120, seed=6)
    result = run(tokens, [14, 21, 28])
    assert result.targets
    for t in result.targets:
        assert t.target_date > t.origin
        assert (t.target_date - t.origin).days == t.horizon_step
        assert 1 <= t.horizon_step <= HORIZON
        assert t.target_date <= ORIGIN
    origins = [f.origin for f in result.folds]
    assert origins == sorted(set(origins))  # folds are ordered in time and never shuffled


@pytest.mark.invariant("I-E1")
@pytest.mark.parametrize(
    "bad_offsets",
    [[21, 21], [14, 21]],  # duplicate; unsorted when passed as given below
)
def test_duplicate_or_unsorted_origins_are_rejected(bad_offsets: list[int]) -> None:
    tokens = noisy_weekly_tokens(100)
    origins = [origin_at(o) for o in bad_offsets]
    with pytest.raises(ValueError, match="strictly increasing"):
        evaluate_series(
            days_from_tokens(tokens, ORIGIN),
            series_key="s",
            base_unit="each",
            is_discrete=True,
            origins=origins,
            horizon=HORIZON,
            models=MODELS,
            registry=default_registry(),
            forecast_cfg=ForecastConfig(),
            model_cfg=ModelConfig(),
            rng=CounterRandom(1),
        )


def test_an_origin_whose_targets_run_past_the_data_is_rejected() -> None:
    with pytest.raises(ValueError, match="inside the data"):
        run(noisy_weekly_tokens(100), [HORIZON - 1])
    with pytest.raises(ValueError, match="inside the data"):
        run(noisy_weekly_tokens(100), [100])  # before the first date


def test_history_with_a_missing_date_is_a_defect_not_a_gap() -> None:
    days = days_from_tokens(noisy_weekly_tokens(60), ORIGIN)
    del days[30]
    with pytest.raises(ValueError, match="consecutive"):
        evaluate_series(
            days,
            series_key="s",
            base_unit="each",
            is_discrete=True,
            origins=[origin_at(20)],
            horizon=HORIZON,
            models=MODELS,
            registry=default_registry(),
            forecast_cfg=ForecastConfig(),
            model_cfg=ModelConfig(),
            rng=CounterRandom(1),
        )
    with pytest.raises(ValueError, match="needs history"):
        evaluate_series(
            [],
            series_key="s",
            base_unit="each",
            is_discrete=True,
            origins=[],
            horizon=HORIZON,
            models=MODELS,
            registry=default_registry(),
            forecast_cfg=ForecastConfig(),
            model_cfg=ModelConfig(),
            rng=CounterRandom(1),
        )


def test_the_training_window_is_a_prefix_cut_to_the_configured_length() -> None:
    # 100 days of 50, then 40 days of 3; the origin is day 125, so a 20-day window sees only 3s
    tokens: list[Any] = [50] * 100 + [3] * 40
    result = run(tokens, [14], models=("historical_mean",), cfg=ForecastConfig(window_days=20))
    assert result.targets
    assert all(set(t.quantiles) == {Fraction(3)} for t in result.targets)
    wide = run(tokens, [14], models=("historical_mean",), cfg=ForecastConfig(window_days=140))
    assert any(Fraction(50) in t.quantiles for t in wide.targets)


# ---------------------------------------------------------------- strata and actuals (I-E3, I-E4)
@pytest.mark.invariant("I-E3")
@pytest.mark.invariant("I-E4")
def test_target_days_are_placed_in_their_stratum_with_the_right_actual() -> None:
    tokens = noisy_weekly_tokens(100, seed=3)
    offset = 21
    base = len(tokens) - offset  # index of the first target day is base (origin is base - 1)
    tokens[base + 0] = "m"  # missing actual
    tokens[base + 1] = ("c", 7)  # sold 7 on a zero-stock day
    tokens[base + 2] = ("p", 6)  # sold 6 with a positive stock count
    tokens[base + 3] = "z"  # a covered zero
    result = run(tokens, [offset], models=("historical_mean",))
    by_step = {t.horizon_step: t for t in result.targets}
    assert (by_step[1].stratum, by_step[1].actual) == (Stratum.MISSING, None)
    assert (by_step[2].stratum, by_step[2].actual) == (Stratum.CENSORED, Fraction(7))
    assert (by_step[3].stratum, by_step[3].actual) == (Stratum.UNCENSORED_CONFIRMED, Fraction(6))
    assert (by_step[4].stratum, by_step[4].actual) == (Stratum.UNCENSORED_UNVERIFIED, Fraction(0))
    assert len(by_step) == HORIZON  # a missing target is kept and labelled, never dropped


@pytest.mark.invariant("I-E3")
def test_a_missing_actual_is_not_scored_as_a_zero() -> None:
    tokens = noisy_weekly_tokens(100, seed=3)
    gap = list(tokens)
    zero = list(tokens)
    position = len(tokens) - 21
    gap[position], zero[position] = "m", 0
    with_gap = {t.target_date: t for t in run(gap, [21]).targets if t.model_id == "naive"}
    with_zero = {t.target_date: t for t in run(zero, [21]).targets if t.model_id == "naive"}
    day = origin_at(21) + timedelta(days=1)  # the first target day
    assert with_gap[day].actual is None
    assert with_zero[day].actual == Fraction(0)
    assert with_gap[day].quantiles == with_zero[day].quantiles  # the forecast cannot depend on it


# ---------------------------------------------------------------- availability counts (I-E9)
@pytest.mark.invariant("I-E9")
def test_an_ineligible_model_is_counted_by_reason_not_dropped_or_scored_as_zero() -> None:
    # 20 days of history at the first origin: seasonal naive needs 28 usable days
    tokens = noisy_weekly_tokens(60, seed=5)
    result = run(tokens, [40, 14], models=("seasonal_naive", "historical_mean"))
    early, late = origin_at(40), origin_at(14)
    scored = {(t.model_id, t.origin) for t in result.targets}
    assert ("historical_mean", early) in scored
    assert ("seasonal_naive", early) not in scored
    assert ("seasonal_naive", late) in scored
    reasons = result.unavailable["seasonal_naive"]
    assert reasons["ineligible:too_few_usable_days"] == 1
    assert result.unavailable["historical_mean"] == {}


@pytest.mark.invariant("I-E9")
def test_an_origin_that_fails_a_data_gate_is_counted_for_every_model() -> None:
    tokens = noisy_weekly_tokens(60, seed=5)
    result = run(tokens, [50, 14])  # 10 days of history at the first origin: cold start
    folds = {f.origin: f for f in result.folds}
    assert folds[origin_at(50)] == folds[origin_at(50)].__class__(
        origin_at(50), False, "cold_start"
    )
    assert folds[origin_at(14)].evaluated
    for model in MODELS:
        assert result.unavailable[model]["gate:cold_start"] == 1
    assert all(t.origin != origin_at(50) for t in result.targets)


def test_a_model_failure_is_counted_and_never_aborts_the_fold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Failing:
        model_id = "naive"
        version = "9"

        def eligibility(self, *args: Any) -> Any:
            from memreda.forecasting.api import Eligibility

            return Eligibility(True)

        def forecast(self, *args: Any) -> ModelFailure:
            return ModelFailure("heavy_tail_posterior", "a <= 3")

    registry: dict[str, Any] = {**default_registry(), "naive": Failing()}
    result = evaluate_series(
        days_from_tokens(noisy_weekly_tokens(100), ORIGIN),
        series_key="s",
        base_unit="each",
        is_discrete=True,
        origins=[origin_at(21)],
        horizon=HORIZON,
        models=("naive", "historical_mean"),
        registry=registry,
        forecast_cfg=ForecastConfig(),
        model_cfg=ModelConfig(),
        rng=CounterRandom(1),
    )
    assert result.unavailable["naive"] == {"failed:heavy_tail_posterior": 1}
    assert {t.model_id for t in result.targets} == {"historical_mean"}


def test_every_model_scores_the_same_targets_when_all_are_eligible() -> None:
    result = run(noisy_weekly_tokens(150, seed=8), [14, 21, 28])
    keys = {m: {t.key for t in result.targets if t.model_id == m} for m in MODELS}
    assert keys["seasonal_naive"] == keys["historical_mean"] == keys["naive"]
    assert len(keys["naive"]) == 3 * HORIZON


# ---------------------------------------------------------------- scale, determinism
def test_the_in_sample_mase_scale_comes_from_the_fold_window_only() -> None:
    tokens = noisy_weekly_tokens(120, seed=11)
    result = run(tokens, [14], models=("historical_mean",))
    scales = {t.mase_scale for t in result.targets}
    assert len(scales) == 1
    scale = scales.pop()
    assert scale is not None
    assert scale > 0
    assert {t.series_class for t in result.targets} <= {"smooth", "erratic"}


def test_sparse_series_get_no_mase_scale_with_the_reason() -> None:
    tokens: list[Any] = [0, 0, 0, 5, 0, 0, 0, 0, 7, 0] * 12
    result = run(tokens, [21], models=("historical_mean",))
    assert result.targets
    assert all(t.mase_scale is None for t in result.targets)
    assert {t.mase_scale_reason for t in result.targets} == {"class_not_applicable"}


def test_the_same_inputs_give_the_same_result_whatever_the_seed() -> None:
    tokens = noisy_weekly_tokens(150, seed=2)
    assert run(tokens, [14, 21], seed=1) == run(tokens, [14, 21], seed=1)
    assert run(tokens, [14, 21], seed=1) == run(
        tokens, [14, 21], seed=999
    )  # baselines use no draws
