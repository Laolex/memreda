"""``rule_v1``, approved at the task 17 checkpoint and activated by task 20a (design 4.3, R8).

Each clause of the rule on a SYNTHETIC series built for it, the fallback chain contract
(every candidate once, in order; I-F11), and the stability of policy and configuration
documents that stored runs depend on for replay.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest

from memreda.forecasting.domain.config import (
    ForecastConfig,
    InvalidConfigDocument,
    ModelConfig,
    config_from_canonical,
)
from memreda.forecasting.domain.models.registry import default_registry
from memreda.forecasting.domain.policy import (
    RULE_V1,
    SLICE_V0,
    AttemptStatus,
    Policy,
    SeriesForecast,
    UnknownPolicy,
    validate_chain,
)
from memreda.forecasting.domain.series import SeriesClass, profile_series
from tests.fixtures.synthetic.forecasting import build, forecast, noisy_weekly_tokens
from tests.unit.test_forecast_policy import spies

SMOOTH = noisy_weekly_tokens(182, seed=3)
# A sale on one day in four (sizes 1-3): intermittent, never smooth.
INTERMITTENT = [(1 + i % 3) if i % 4 == 0 else 0 for i in range(182)]
# The store is closed on one weekday; those days are claimed zeros. Closure is never inferred.
CLOSED_WEEKDAY = [0 if i % 7 == 3 else v for i, v in enumerate(SMOOTH)]


def series_class(tokens: list[Any]) -> SeriesClass:
    return profile_series(build(tokens), ForecastConfig()).series_class


def run(tokens: list[Any], **kw: Any) -> SeriesForecast:
    return forecast(tokens, policy=RULE_V1, **kw)


def statuses(chain: Any) -> list[tuple[str, AttemptStatus]]:
    return [(e.model_id, e.status) for e in chain]


def check_chains(result: SeriesForecast, policy: Policy = RULE_V1) -> None:
    """Every candidate once, in policy order, and the baseline never the primary."""
    p = result.primary
    validate_chain(
        p.chain,
        produced=p.produced,
        model_id=p.model_id,
        requested_model=p.requested_model or "",
        candidates=policy.primary_candidates,
    )
    if result.baseline is not None:
        b = result.baseline
        validate_chain(
            b.chain,
            produced=b.produced,
            model_id=b.model_id,
            requested_model=b.requested_model or "",
            candidates=policy.baseline_candidates,
        )
        assert b.model_id != p.model_id


def test_a_smooth_discrete_series_is_forecast_by_negbin_with_historical_mean_as_baseline() -> None:
    result = run(SMOOTH)
    assert series_class(SMOOTH) is SeriesClass.SMOOTH
    assert result.primary.model_id == "negbin"
    assert result.primary.requested_model == "negbin"
    assert "fallback_used" not in result.primary.flags
    assert statuses(result.primary.chain) == [
        ("negbin", AttemptStatus.SELECTED),
        ("historical_mean", AttemptStatus.NOT_TRIED),
    ]
    assert result.baseline is not None
    assert statuses(result.baseline.chain) == [
        ("historical_mean", AttemptStatus.SELECTED),
        ("naive", AttemptStatus.NOT_TRIED),
    ]
    check_chains(result)


def test_a_series_that_is_not_smooth_is_not_asked_of_negbin() -> None:
    reg = spies()
    result = run(INTERMITTENT, registry=reg)
    assert series_class(INTERMITTENT) is not SeriesClass.SMOOTH
    negbin, mean = result.primary.chain
    assert (negbin.model_id, negbin.status) == ("negbin", AttemptStatus.NOT_APPLICABLE)
    assert negbin.reasons == ("rule:class_not_smooth",)
    assert reg["negbin"].eligibility_calls == 0  # the policy did not ask the model
    assert reg["negbin"].forecast_calls == 0
    assert (mean.model_id, mean.status) == ("historical_mean", AttemptStatus.SELECTED)
    # the rule chose historical_mean, so it is the requested model: no fallback, not degraded
    assert result.primary.requested_model == "historical_mean"
    assert "fallback_used" not in result.primary.flags
    check_chains(result)


def test_a_continuous_unit_is_not_asked_of_negbin_even_when_smooth() -> None:
    result = run(SMOOTH, is_discrete=False, base_unit="kg")
    negbin = result.primary.chain[0]
    assert negbin.status is AttemptStatus.NOT_APPLICABLE
    assert negbin.reasons == ("rule:unit_not_discrete",)
    assert result.primary.model_id == "historical_mean"
    check_chains(result)


def test_when_the_primary_is_historical_mean_the_baseline_is_naive() -> None:
    result = run(INTERMITTENT)
    assert result.primary.model_id == "historical_mean"
    assert result.baseline is not None
    assert statuses(result.baseline.chain) == [
        ("historical_mean", AttemptStatus.SKIPPED),
        ("naive", AttemptStatus.SELECTED),
    ]
    check_chains(result)


def test_a_closed_weekday_falls_back_to_historical_mean_and_records_degenerate_level() -> None:
    """Closure is never inferred: the claimed zeros make negbin's weekday level degenerate, the
    failure is stored, and the forecast says it is a fallback."""
    result = run(CLOSED_WEEKDAY)
    assert series_class(CLOSED_WEEKDAY) is SeriesClass.SMOOTH
    negbin, mean = result.primary.chain
    assert negbin.status is AttemptStatus.FAILED
    assert negbin.reasons[0].startswith("degenerate_level")
    assert (mean.model_id, mean.status) == ("historical_mean", AttemptStatus.SELECTED)
    assert result.primary.requested_model == "negbin"
    assert "fallback_used" in result.primary.flags
    assert result.primary.degraded
    check_chains(result)


def test_a_gate_refusal_asks_no_model_under_rule_v1_either() -> None:
    result = run([0] * 182)  # never sold: no_demand_observed
    assert not result.primary.produced
    assert {e.status for e in result.primary.chain} == {AttemptStatus.NOT_EVALUATED}
    assert [e.model_id for e in result.primary.chain] == list(RULE_V1.primary_candidates)


def test_comparators_are_never_candidates() -> None:
    assert not set(RULE_V1.comparators) & {
        *RULE_V1.primary_candidates,
        *RULE_V1.baseline_candidates,
    }
    assert set(RULE_V1.comparators) <= set(default_registry())


# ---------------------------------------------------------------- documents stored runs rely on


def test_the_slice_v0_document_is_unchanged() -> None:
    """Stored slice_v0 runs hash this document; it must stay byte-identical."""
    assert SLICE_V0.canonical() == {
        "policy_id": "slice_v0",
        "version": "1",
        "primary_candidates": ["seasonal_naive", "historical_mean"],
        "baseline_candidates": ["historical_mean", "naive"],
        "comparators": ["historical_mean", "naive"],
    }


@pytest.mark.parametrize("policy", [SLICE_V0, RULE_V1])
def test_a_policy_is_rebuilt_exactly_from_its_document(policy: Policy) -> None:
    assert Policy.from_canonical(policy.canonical()) == policy


@pytest.mark.parametrize(
    "change",
    [
        {"conditions": [["negbin", "weather_permitting"]]},  # unknown condition
        {"conditions": [["tsb_empirical", "discrete_smooth"]]},  # not a candidate
        {"extra": 1},
        {"primary_candidates": "negbin"},  # not a list: would not round-trip
    ],
)
def test_a_policy_document_this_code_cannot_run_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(UnknownPolicy):
        Policy.from_canonical(RULE_V1.canonical() | change)


@pytest.mark.parametrize(
    "config",
    [
        ForecastConfig(),
        ForecastConfig(window_days=120, min_usable_fraction=Fraction(2, 3)),
        ModelConfig(),
        ModelConfig(windows=False, tsb_alpha=Fraction(1, 7), negbin_variant="plugin"),
    ],
)
def test_a_configuration_is_rebuilt_exactly_from_its_document(config: Any) -> None:
    assert config_from_canonical(type(config), config.canonical()) == config


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: {k: v for k, v in d.items() if k != "windows"},  # missing
        lambda d: d | {"surprise": 1},  # unknown
        lambda d: d | {"windows": "yes"},  # wrong type
        lambda d: d | {"residual_min_pairs": 20.0},  # a float is not exact text
        lambda d: d | {"tsb_alpha": "1/0"},
    ],
)
def test_a_configuration_document_that_does_not_round_trip_is_refused(mutate: Any) -> None:
    with pytest.raises(InvalidConfigDocument):
        config_from_canonical(ModelConfig, mutate(ModelConfig().canonical()))


def test_windows_off_is_part_of_the_document() -> None:
    off = replace(ModelConfig(), windows=False)
    assert off.canonical() != ModelConfig().canonical()
    assert config_from_canonical(ModelConfig, off.canonical()).windows is False
