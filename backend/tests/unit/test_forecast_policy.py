"""Policy, fallback chain and outcome taxonomy for one series (I-F11, I-F13, I-F21).

Fake and spy models prove behaviour rather than trusting the code: an ineligible model's
``forecast`` must never be called, failures must be typed, and nothing may raise.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any, ClassVar

import pytest

from memreda.core.random import RandomSource
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.flags import FLAGS
from memreda.forecasting.domain.gates import Outcome, ReasonCode
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastResult,
    ModelFailure,
)
from memreda.forecasting.domain.models.registry import default_registry
from memreda.forecasting.domain.policy import (
    SLICE_V0,
    AttemptStatus,
    Role,
    SeriesForecast,
)
from memreda.forecasting.domain.series import SeriesProfile, SeriesView
from tests.fixtures.synthetic.forecasting import ORIGIN, forecast, weekly_tokens


class Spy:
    """Delegates to a real model and counts every call."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.version = inner.version
        self.eligibility_calls = 0
        self.forecast_calls = 0
        self.seeds: list[int] = []

    def eligibility(self, *args: Any) -> Eligibility:
        self.eligibility_calls += 1
        return self.inner.eligibility(*args)  # type: ignore[no-any-return]

    def forecast(
        self,
        view: SeriesView,
        profile: SeriesProfile,
        horizon: int,
        cfg: ModelConfig,
        rng: RandomSource,
    ) -> ForecastResult | ModelFailure:
        self.forecast_calls += 1
        self.seeds.append(rng.seed)
        return self.inner.forecast(view, profile, horizon, cfg, rng)  # type: ignore[no-any-return]


def spies() -> dict[str, Any]:
    return {k: Spy(m) for k, m in default_registry().items()}


class _Always:
    version: ClassVar[str] = "9"
    model_id: ClassVar[str] = "seasonal_naive"

    def eligibility(self, *args: Any) -> Eligibility:
        return Eligibility(True)


class Failing(_Always):
    def forecast(self, *args: Any) -> ModelFailure:
        return ModelFailure("heavy_tail_posterior", "a <= 3")


class Raising(_Always):
    def forecast(self, *args: Any) -> ForecastResult:
        raise RuntimeError("secret value 12345 must never be stored")


class WrongLength(_Always):
    def forecast(self, view: SeriesView, *args: Any) -> ForecastResult:
        one = DayForecast(view.origin + timedelta(days=1), 1, Empirical((Decimal(1),), (1,)), {})
        return ForecastResult((one,), {}, frozenset())


# ---------------------------------------------------------------- the normal path
def test_a_healthy_series_gets_a_primary_and_a_distinct_baseline() -> None:
    out = forecast(weekly_tokens(90))
    assert out.gate.passed
    assert out.primary.outcome is Outcome.PRODUCED
    assert (out.primary.model_id, out.primary.requested_model) == (
        "seasonal_naive",
        "seasonal_naive",
    )
    assert out.baseline is not None
    assert out.baseline.produced
    assert out.baseline.model_id == "historical_mean"
    # every candidate is recorded; after the selected one nothing is fitted
    assert [e.status for e in out.primary.chain] == [
        AttemptStatus.SELECTED,
        AttemptStatus.NOT_TRIED,
    ]
    assert out.primary.reason_code is None
    assert out.primary.result is not None
    assert len(out.primary.result.days) == 14
    assert "fallback_used" not in out.primary.flags
    assert not out.primary.degraded
    # every forecast says its settings are unvalidated, until a backtest id is attached (R20.3)
    assert "params_default_unvalidated" in out.primary.flags
    assert "params_default_unvalidated" in out.baseline.flags


def test_every_flag_a_result_carries_is_in_the_catalogue() -> None:
    out = forecast(weekly_tokens(90))
    for role in (out.primary, out.baseline):
        assert role is not None
        assert role.flags <= set(FLAGS), role.flags - set(FLAGS)


def test_the_baseline_is_never_the_same_model_as_the_primary() -> None:
    out = forecast([3, 5] * 10)  # 20 days: seasonal naive needs 28, so the primary falls back
    assert out.primary.model_id == "historical_mean"
    assert [(e.model_id, e.status) for e in out.baseline.chain] == [  # type: ignore[union-attr]
        ("historical_mean", AttemptStatus.SKIPPED),
        ("naive", AttemptStatus.INELIGIBLE),
    ]


# ------------------------------------------------------- fallback is recorded, never silent
def test_a_fallback_is_recorded_flagged_and_degraded() -> None:
    out = forecast([3, 5] * 10)
    primary = out.primary
    assert primary.requested_model == "seasonal_naive"
    assert primary.model_id == "historical_mean"
    assert "fallback_used" in primary.flags
    assert primary.degraded
    seasonal, mean = primary.chain
    assert (seasonal.model_id, seasonal.status) == ("seasonal_naive", AttemptStatus.INELIGIBLE)
    assert "too_few_usable_days" in seasonal.reasons
    assert (mean.model_id, mean.status) == ("historical_mean", AttemptStatus.SELECTED)


def test_a_primary_without_a_baseline_says_so_and_stays_a_forecast() -> None:
    out = forecast([3, 5] * 10)
    assert out.primary.produced
    assert out.baseline is not None
    assert not out.baseline.produced
    assert out.baseline.reason_code is ReasonCode.MODEL_INELIGIBLE
    assert out.baseline.reason_detail["ineligible"]["naive"] == [
        "too_few_usable_days",
        "too_few_residual_pairs:1",  # 20 days leave 19 lag-1 pairs, below the 20 required
    ]
    assert "baseline_unavailable" in out.primary.flags


def test_every_attempt_is_stored_with_its_version_and_every_reason() -> None:
    out = forecast([3, 5] * 10)
    stored = [e.as_dict() for e in out.primary.chain]
    assert stored == [
        {
            "model_id": "seasonal_naive",
            "version": "1",
            "status": "ineligible",
            "reasons": ["too_few_usable_days", "too_few_residual_pairs:7"],
        },
        {"model_id": "historical_mean", "version": "1", "status": "selected", "reasons": []},
    ]


# ------------------------------------------------------- an ineligible model never runs (I-F11)
@pytest.mark.invariant("I-F11")
def test_a_series_that_fails_a_data_gate_runs_no_model_at_all() -> None:
    registry = spies()
    out = forecast(["m"] * 40, registry=registry)
    assert out.primary.outcome is Outcome.NOT_PRODUCED
    assert out.primary.reason_code is ReasonCode.COLD_START
    assert out.baseline is None
    # the gate refused the series: every candidate is recorded as not evaluated, and no
    # model was asked anything (insufficient evidence, not ineligibility)
    assert [(e.model_id, e.status, e.reasons) for e in out.primary.chain] == [
        (m, AttemptStatus.NOT_EVALUATED, ("gate:cold_start",))
        for m in ("seasonal_naive", "historical_mean")
    ]
    assert out.primary.result is None
    assert all(s.eligibility_calls == 0 and s.forecast_calls == 0 for s in registry.values())


@pytest.mark.invariant("I-F11")
def test_an_ineligible_model_is_asked_but_never_run() -> None:
    registry = spies()
    forecast([3, 5] * 10, registry=registry)
    assert registry["seasonal_naive"].eligibility_calls == 1
    assert registry["seasonal_naive"].forecast_calls == 0  # ineligible: asked, never run
    assert registry["naive"].forecast_calls == 0
    assert registry["historical_mean"].forecast_calls == 1


@pytest.mark.invariant("I-F11")
def test_models_after_the_selected_one_are_not_tried() -> None:
    registry = spies()
    forecast(weekly_tokens(90), registry=registry)
    # primary seasonal_naive; baseline historical_mean; naive is recorded but never fitted
    assert registry["seasonal_naive"].forecast_calls == 1
    assert registry["historical_mean"].forecast_calls == 1  # as the baseline only
    assert registry["naive"].forecast_calls == 0
    assert registry["naive"].eligibility_calls == 1  # its eligibility is recorded in the chain


def test_the_roles_get_different_deterministic_random_streams() -> None:
    first, second = spies(), spies()
    forecast(weekly_tokens(90), registry=first, seed=5)
    forecast(weekly_tokens(90), registry=second, seed=5)
    assert first["seasonal_naive"].seeds == second["seasonal_naive"].seeds  # same seed, same stream
    assert first["seasonal_naive"].seeds != first["historical_mean"].seeds  # roles are separate
    other = spies()
    forecast(weekly_tokens(90), registry=other, seed=6)
    assert other["seasonal_naive"].seeds != first["seasonal_naive"].seeds


# ---------------------------------------------------------------- reasons for no forecast
def test_when_no_model_is_eligible_the_reason_lists_each_models_reasons() -> None:
    strict = ModelConfig(
        seasonal_naive_min_usable=1000, historical_mean_min_usable=1000, naive_min_usable=1000
    )
    out = forecast(weekly_tokens(90), model_cfg=strict)
    assert out.gate.passed  # the data is fine; the models are what is unavailable
    assert out.primary.reason_code is ReasonCode.MODEL_INELIGIBLE
    assert set(out.primary.reason_detail["ineligible"]) == {"seasonal_naive", "historical_mean"}
    assert out.primary.reason_detail["failed"] == {}
    assert out.baseline is None
    assert not out.primary.produced
    assert out.primary.result is None


def test_a_model_that_returns_a_typed_failure_moves_to_the_next_candidate() -> None:
    registry: dict[str, Any] = {**default_registry(), "seasonal_naive": Failing()}
    out = forecast(weekly_tokens(90), registry=registry)
    assert out.primary.model_id == "historical_mean"
    failed = out.primary.chain[0]
    assert (failed.status, failed.reasons) == (
        AttemptStatus.FAILED,
        ("heavy_tail_posterior:a <= 3",),
    )
    assert "fallback_used" in out.primary.flags


def test_when_every_eligible_model_fails_the_outcome_is_model_failure() -> None:
    registry: dict[str, Any] = {
        **default_registry(),
        "seasonal_naive": Failing(),
        "historical_mean": Failing(),
    }
    out = forecast(weekly_tokens(90), registry=registry)
    assert out.primary.reason_code is ReasonCode.MODEL_FAILURE
    assert set(out.primary.reason_detail["failed"]) == {"seasonal_naive", "historical_mean"}
    assert out.baseline is None


@pytest.mark.invariant("I-F13")
def test_an_exception_inside_a_model_becomes_a_typed_failure_without_leaking_its_message() -> None:
    registry: dict[str, Any] = {**default_registry(), "seasonal_naive": Raising()}
    out = forecast(weekly_tokens(90), registry=registry)
    entry = out.primary.chain[0]
    assert entry.status is AttemptStatus.FAILED
    assert entry.reasons == ("unexpected_error:RuntimeError",)
    assert "12345" not in repr(out)  # the exception class is stored, never its message or data
    assert out.primary.model_id == "historical_mean"  # the series still got a forecast


@pytest.mark.invariant("I-F13")
def test_an_invalid_model_result_is_a_failure_not_an_accepted_forecast() -> None:
    registry: dict[str, Any] = {**default_registry(), "seasonal_naive": WrongLength()}
    out = forecast(weekly_tokens(90), registry=registry)
    assert out.primary.chain[0].reasons == ("invalid_result:wrong_horizon_length",)
    assert out.primary.model_id == "historical_mean"


@pytest.mark.invariant("I-F21")
def test_unsupported_input_is_a_gate_result_and_runs_no_model() -> None:
    registry = spies()
    tokens: list[Any] = [3] * 30
    tokens[10] = Decimal("2.5")  # a fraction for a discrete unit
    out = forecast(tokens, registry=registry)
    assert out.primary.reason_code is ReasonCode.UNSUPPORTED_INPUT
    assert out.primary.contributing == ("unsupported_input:non_integer_discrete_quantity",)
    assert out.baseline is None
    assert all(s.eligibility_calls == 0 for s in registry.values())


@pytest.mark.invariant("I-F21")
def test_a_not_produced_result_has_no_distribution_and_a_reason() -> None:
    for tokens in (["m"] * 40, [0] * 30, [4] * 5, [*[4] * 10, *["m"] * 7]):
        out = forecast(tokens)
        assert out.primary.outcome is Outcome.NOT_PRODUCED
        assert out.primary.reason_code is not None
        assert out.primary.result is None
        assert out.primary.model_id is None
        assert out.baseline is None


# ---------------------------------------------------------------- determinism and masked values
@pytest.mark.invariant("I-F4")
def test_the_same_input_gives_an_identical_result_whatever_the_seed() -> None:
    # The baselines use no randomness, so even the seed cannot change their output.
    a = forecast(weekly_tokens(90), seed=1)
    b = forecast(weekly_tokens(90), seed=1)
    c = forecast(weekly_tokens(90), seed=999)
    assert a == b
    assert a.primary.result == c.primary.result
    assert a.baseline is not None
    assert a.baseline.result == c.baseline.result  # type: ignore[union-attr]


@pytest.mark.invariant("I-F8")
def test_the_sales_on_a_stockout_day_never_reach_a_forecast() -> None:
    base: list[Any] = weekly_tokens(90)
    one = [*base[:-20], ("c", 1), *base[-19:]]
    other = [*base[:-20], ("c", 5000), *base[-19:]]
    assert forecast(one) == forecast(other)


@pytest.mark.invariant("I-F7")
def test_a_missing_day_is_not_a_zero_in_the_forecast() -> None:
    base: list[Any] = weekly_tokens(90)
    gap = [*base[:-10], "m", *base[-9:]]
    zero = [*base[:-10], 0, *base[-9:]]
    assert forecast(gap).primary.result != forecast(zero).primary.result


def test_the_role_of_each_result_is_labelled() -> None:
    out = forecast(weekly_tokens(90))
    assert out.primary.role is Role.PRIMARY
    assert out.baseline is not None
    assert out.baseline.role is Role.BASELINE


def test_policy_serializes_for_the_config_hash() -> None:
    assert SLICE_V0.canonical() == {
        "policy_id": "slice_v0",
        "version": "1",
        "primary_candidates": ["seasonal_naive", "historical_mean"],
        "baseline_candidates": ["historical_mean", "naive"],
        "comparators": ["historical_mean", "naive"],
    }
    changed = replace(SLICE_V0, version="2")
    assert changed.canonical() != SLICE_V0.canonical()


def test_forecast_origin_is_aligned_for_every_role_and_step() -> None:
    out: SeriesForecast = forecast(weekly_tokens(90), horizon=10)
    for role in (out.primary, out.baseline):
        assert role is not None
        assert role.result is not None
        assert [d.target_date for d in role.result.days] == [
            ORIGIN + timedelta(days=h) for h in range(1, 11)
        ]
