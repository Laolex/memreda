"""Calendar-indexed series, exposure, gates, classification, flags and input hash.

All data is synthetic (tests/fixtures/synthetic/forecasting.py).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

from memreda.forecasting.domain.config import ForecastConfig, PreExposurePolicy
from memreda.forecasting.domain.flags import FLAGS, Severity, is_degraded
from memreda.forecasting.domain.gates import (
    GateResult,
    ReasonCode,
    evaluate_gates,
    unsupported_input_result,
)
from memreda.forecasting.domain.hashing import INPUT_FORMAT, input_sha256
from memreda.forecasting.domain.series import (
    Censoring,
    DayInput,
    DayState,
    ExposureBasis,
    ExposureEvidence,
    InputStatus,
    RejectedInput,
    SeriesClass,
    SeriesContractError,
    build_series,
    classify,
    profile_series,
    window_only_exposure,
)
from tests.fixtures.synthetic.forecasting import (
    COVERAGE_BATCH,
    NO_EVIDENCE,
    ORIGIN,
    PRODUCT,
    SALES_BATCH,
    STORE,
    build,
    compressed_lag_pairs,
    day_input,
    days_from_tokens,
    evidence_before_window,
)

CFG = ForecastConfig()


def states(tokens: list[Any], **kw: Any) -> list[DayState]:
    return [d.state for d in build(tokens, **kw).days]


def gate(tokens: list[Any], **kw: Any) -> GateResult:
    series = build(tokens, **kw)
    return evaluate_gates(profile_series(series, CFG), CFG)


# ---------------------------------------------------------------- states
@pytest.mark.invariant("I-F7")
@pytest.mark.invariant("I-F8")
def test_every_status_maps_to_one_state_and_masked_days_hold_no_number() -> None:
    series = build([5, 0, "z", "m", ("c", 9), ("cm",)])
    assert [d.state for d in series.days] == [
        DayState.USABLE_POSITIVE,
        DayState.USABLE_ZERO,  # explicit zero row
        DayState.USABLE_ZERO,  # coverage claim
        DayState.MASKED_MISSING,
        DayState.MASKED_CENSORED,  # the 9 sold on a zero-stock day is dropped (I-F8)
        DayState.MASKED_CENSORED,  # censored without any sales row
    ]
    assert [d.value for d in series.days] == [Decimal(5), Decimal(0), Decimal(0)] + [None] * 3
    assert [d.from_coverage for d in series.days][:3] == [False, False, True]


@pytest.mark.invariant("I-F7")
def test_calendar_is_preserved_whatever_the_gaps() -> None:
    tokens = [3, "m", "m", 4, ("cm",), 6, "m", 2]
    series = build(tokens)
    assert len(series.days) == len(tokens)
    assert [d.date for d in series.days] == [ORIGIN - timedelta(days=7 - i) for i in range(8)]
    assert series.days[-1].date == series.origin


@pytest.mark.invariant("I-F1")
def test_a_series_cannot_contain_a_date_after_the_origin() -> None:
    inputs = days_from_tokens([1, 2, 3])
    extra = day_input(ORIGIN + timedelta(days=1), 4)
    with pytest.raises(SeriesContractError, match="origin"):
        build_series(
            [*inputs, extra],
            origin=ORIGIN,
            base_unit="each",
            is_discrete=True,
            exposure=NO_EVIDENCE,
            config=CFG,
        )


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d[:1] + d[2:], "consecutive"),  # a deleted date is a defect, not a gap
        (lambda d: [d[0], d[0], *d[1:]], "consecutive"),
        (lambda d: list(reversed(d)), "origin|consecutive"),
        (lambda d: [], "at least one"),
    ],
)
def test_structural_defects_raise_rather_than_being_repaired(mutate, message: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(SeriesContractError, match=message):
        build_series(
            mutate(days_from_tokens([1, 2, 3, 4])),
            origin=ORIGIN,
            base_unit="each",
            is_discrete=True,
            exposure=NO_EVIDENCE,
            config=CFG,
        )


def test_inconsistent_day_records_raise() -> None:
    bad_missing = DayInput(ORIGIN, InputStatus.MISSING, Decimal(1), Censoring.NO_INVENTORY_EVIDENCE)
    bad_observed = DayInput(ORIGIN, InputStatus.OBSERVED, None, Censoring.NO_INVENTORY_EVIDENCE)
    for bad in (bad_missing, bad_observed):
        with pytest.raises(SeriesContractError):
            build_series(
                [bad],
                origin=ORIGIN,
                base_unit="each",
                is_discrete=True,
                exposure=NO_EVIDENCE,
                config=CFG,
            )


# ---------------------------------------------------------------- G0 data contract
@pytest.mark.parametrize(
    ("quantity", "discrete", "code"),
    [
        ("-1", True, "negative_quantity"),
        ("1000000000001", True, "quantity_above_limit"),
        ("2.5", True, "non_integer_discrete_quantity"),
    ],
)
def test_contract_violations_are_unsupported_input_not_exceptions(
    quantity: str, discrete: bool, code: str
) -> None:
    days = days_from_tokens([1, 2, 3])
    days[1] = DayInput(
        days[1].date, InputStatus.OBSERVED, Decimal(quantity), Censoring.NO_INVENTORY_EVIDENCE
    )
    result = build_series(
        days,
        origin=ORIGIN,
        base_unit="each",
        is_discrete=discrete,
        exposure=NO_EVIDENCE,
        config=CFG,
    )
    assert isinstance(result, RejectedInput)
    assert result.codes == (code,)
    gated = unsupported_input_result(result)
    assert gated.reason is ReasonCode.UNSUPPORTED_INPUT
    assert gated.contributing == (f"unsupported_input:{code}",)


def test_a_fraction_is_fine_for_a_continuous_unit() -> None:
    series = build([Decimal("2.5"), 1], is_discrete=False, base_unit="kg")
    assert series.days[0].value == Decimal("2.5")


# ---------------------------------------------------------------- exposure (I-F20)
@pytest.mark.invariant("I-F20")
def test_evidence_before_the_window_masks_nothing() -> None:
    series = build(["z", "z", 0, 4, "z"], exposure=evidence_before_window())
    assert series.exposure.days_masked == 0
    assert DayState.MASKED_PRE_EXPOSURE not in {d.state for d in series.days}


@pytest.mark.invariant("I-F20")
def test_first_sale_inside_the_window_masks_only_covered_zeros_before_it() -> None:
    tokens = ["z", "m", "z", 0, ("cm",), 6, "z", 3]
    inputs = days_from_tokens(tokens)
    evidence = window_only_exposure(inputs)
    assert evidence.first_evidence_date == inputs[5].date
    series = build(tokens, exposure=evidence)
    assert [d.state for d in series.days] == [
        DayState.MASKED_PRE_EXPOSURE,  # covered zero before exposure
        DayState.MASKED_MISSING,  # missing stays missing
        DayState.MASKED_PRE_EXPOSURE,
        DayState.MASKED_PRE_EXPOSURE,  # an explicit zero row is also a zero before exposure
        DayState.MASKED_CENSORED,  # censored keeps its own state (precedence)
        DayState.USABLE_POSITIVE,
        DayState.USABLE_ZERO,  # after exposure a zero is a real zero
        DayState.USABLE_POSITIVE,
    ]
    profile = profile_series(series, CFG)
    assert series.exposure.days_masked == 3
    assert {
        "leading_days_masked",
        "exposure_unestablished",
        "exposure_window_only",
    } <= profile.flags
    assert is_degraded(profile.flags)


def test_all_history_evidence_inside_the_window_is_not_flagged_window_only() -> None:
    inputs = days_from_tokens(["z", "z", 5, 1])
    evidence = ExposureEvidence(inputs[2].date, ExposureBasis.ALL_HISTORY)
    series = build(["z", "z", 5, 1], exposure=evidence)
    flags = profile_series(series, CFG).flags
    assert "leading_days_masked" in flags
    assert "exposure_window_only" not in flags


@pytest.mark.invariant("I-F20")
def test_a_product_with_no_evidence_masks_nothing() -> None:
    series = build(["z"] * 20, exposure=NO_EVIDENCE)
    assert series.exposure.days_masked == 0
    assert all(d.state is DayState.USABLE_ZERO for d in series.days)


def test_keep_policy_leaves_early_zeros_usable() -> None:
    tokens = ["z", "z", 5, 1]
    evidence = window_only_exposure(days_from_tokens(tokens))
    series = build(
        tokens, exposure=evidence, config=ForecastConfig(pre_exposure_policy=PreExposurePolicy.KEEP)
    )
    assert [d.state for d in series.days[:2]] == [DayState.USABLE_ZERO] * 2
    assert series.exposure.policy is PreExposurePolicy.KEEP


def test_positive_stock_alone_is_exposure_evidence() -> None:
    inputs = days_from_tokens(["z", "z", "z", "z"])
    inputs[2] = DayInput(
        inputs[2].date,
        InputStatus.OBSERVED_ZERO,
        Decimal(0),
        Censoring.NO_STOCKOUT_OBSERVED,
        snapshots=2,
    )
    assert window_only_exposure(inputs).first_evidence_date == inputs[2].date


@pytest.mark.invariant("I-F20")
def test_the_exposure_day_itself_is_never_masked_even_when_it_has_zero_sales() -> None:
    # Evidence is a positive stock count on a day with no sales. That day is the exposure
    # start: a real zero (the product was on the shelf), not a pre-exposure day.
    tokens = ["z", "z", ("p", 0), 4, 0]
    inputs = days_from_tokens(tokens)
    evidence = window_only_exposure(inputs)
    assert evidence.first_evidence_date == inputs[2].date
    series = build(tokens, exposure=evidence)
    assert [d.state for d in series.days] == [
        DayState.MASKED_PRE_EXPOSURE,
        DayState.MASKED_PRE_EXPOSURE,
        DayState.USABLE_ZERO,  # the exposure day
        DayState.USABLE_POSITIVE,
        DayState.USABLE_ZERO,
    ]
    assert series.exposure.days_masked == 2


def test_a_positive_sale_before_the_claimed_exposure_start_is_a_contract_error() -> None:
    inputs = days_from_tokens([5, 1, 1])
    with pytest.raises(SeriesContractError, match="before the exposure start"):
        build_series(
            inputs,
            origin=ORIGIN,
            base_unit="each",
            is_discrete=True,
            exposure=ExposureEvidence(inputs[1].date, ExposureBasis.ALL_HISTORY),
            config=CFG,
        )


@pytest.mark.invariant("I-F20")
def test_exposure_never_comes_from_product_created_at() -> None:
    # build_series has no parameter that could carry a catalog creation date (I-F20).
    import inspect

    assert not any("created" in name for name in inspect.signature(build_series).parameters)
    assert not any("age" in name for name in inspect.signature(build_series).parameters)


# ---------------------------------------------------------------- gate ladder
def window(n: int, fill: object = 3) -> list[Any]:
    return [fill] * n


def test_a_healthy_series_passes_every_gate() -> None:
    result = gate(window(30))
    assert result.passed
    assert result.contributing == ()


@pytest.mark.invariant("I-F21")
def test_no_data_at_all_is_cold_start() -> None:
    result = gate(["m"] * 30)
    assert result.reason is ReasonCode.COLD_START
    assert "stale_history" in result.contributing  # both hold; cold start wins


def test_few_days_of_data_is_cold_start_not_insufficient_history() -> None:
    result = gate(["m"] * 20 + [4] * 9)
    assert result.reason is ReasonCode.COLD_START
    assert result.detail["span_days"] == 9


def test_old_data_with_nothing_recent_is_stale() -> None:
    result = gate(window(30) + ["m"] * 7)
    assert result.reason is ReasonCode.STALE_HISTORY


def test_a_long_span_with_too_few_usable_days_is_insufficient_history_by_count() -> None:
    result = gate([4] * 9 + ["m"] * 40 + [4])
    assert result.reason is ReasonCode.INSUFFICIENT_HISTORY
    assert result.contributing == (
        "insufficient_history:too_few_usable_days",
        "insufficient_history:low_usable_fraction",
    )


def test_too_many_gaps_is_insufficient_history_by_fraction() -> None:
    # 20 usable in a span of 50: enough days, fewer than half the calendar
    result = gate([4, "m", "m"] * 7 + [4] * 4 + ["m"] * 25 + [4, 4, 4, 4, 4])
    assert result.reason is ReasonCode.INSUFFICIENT_HISTORY
    assert result.contributing == ("insufficient_history:low_usable_fraction",)


def test_a_history_that_stockouts_hollowed_out_is_censored_history() -> None:
    # 10 usable + 25 censored: without exclusion the series would pass
    result = gate([4] * 3 + [("cm",)] * 25 + [4] * 7)
    assert result.reason is ReasonCode.CENSORED_HISTORY
    assert result.detail["n_censored"] == 25


def test_the_same_shape_with_missing_days_instead_is_not_censored_history() -> None:
    # counterfactual: nothing censored, so the cause is missing data, not stockout exclusion
    result = gate([4] * 3 + ["m"] * 25 + [4] * 7)
    assert result.reason is ReasonCode.INSUFFICIENT_HISTORY


def test_recent_days_all_censored_is_censored_history_not_stale() -> None:
    result = gate(window(40) + [("cm",)] * 7)
    assert result.reason is ReasonCode.CENSORED_HISTORY


@pytest.mark.invariant("I-F21")
def test_all_zero_sales_over_enough_days_is_no_demand_observed() -> None:
    result = gate([0] * 20, exposure=NO_EVIDENCE)
    assert result.reason is ReasonCode.NO_DEMAND_OBSERVED


def test_no_demand_is_not_reported_when_the_data_is_too_short() -> None:
    result = gate([0] * 10, exposure=NO_EVIDENCE)
    assert result.reason is ReasonCode.COLD_START
    assert "no_demand_observed" not in result.contributing


@pytest.mark.invariant("I-F21")
def test_precedence_follows_the_ladder_when_several_gates_hold() -> None:
    result = gate(["m"] * 5 + [0] * 3)
    assert result.reason is ReasonCode.COLD_START
    assert result.contributing[0] == "cold_start"


# ---------------------------------------------------------------- classification
def alternating(high: int, low: int, n_pos: int, n_zero: int) -> list[Any]:
    """``n_pos`` positives alternating high/low, interleaved with ``n_zero`` zeros."""
    positives: list[Any] = [high if i % 2 == 0 else low for i in range(n_pos)]
    zeros: list[Any] = [0] * n_zero
    out: list[Any] = []
    while positives or zeros:
        if positives:
            out.append(positives.pop())
        if zeros:
            out.append(zeros.pop())
    return out


def classify_tokens(tokens: list[Any]) -> SeriesClass:
    return profile_series(build(tokens), CFG).series_class


def test_class_cutoffs_fall_on_the_upper_side_exactly() -> None:
    # 50 positives of 17 and 3: CV² = ((17-3)/(17+3))² = 0.49 exactly. 66 usable: ADI = 1.32.
    at_both = alternating(17, 3, 50, 16)
    assert classify_tokens(at_both) is SeriesClass.LUMPY
    profile = profile_series(build(at_both), CFG)
    assert (profile.adi, profile.cv2) == (Fraction(33, 25), Fraction(49, 100))


def test_one_step_below_each_cutoff() -> None:
    assert classify_tokens(alternating(17, 3, 50, 15)) is SeriesClass.ERRATIC  # ADI 1.30
    assert classify_tokens(alternating(16, 3, 50, 16)) is SeriesClass.INTERMITTENT  # CV² 0.468
    assert classify_tokens(alternating(16, 3, 50, 15)) is SeriesClass.SMOOTH


def test_adi_counts_usable_days_so_masked_days_do_not_inflate_it() -> None:
    dense = alternating(5, 5, 20, 0)
    gappy = [*dense, *["m"] * 30]
    assert profile_series(build(dense), CFG).adi == Fraction(1)
    assert profile_series(build(gappy), CFG).adi == Fraction(1)


def test_no_usable_day_is_unclassified_and_all_zero_is_no_demand() -> None:
    assert classify(0, [], CFG)[0] is SeriesClass.UNCLASSIFIED
    assert classify(30, [], CFG)[0] is SeriesClass.NO_DEMAND_OBSERVED


def test_classification_is_exact_for_decimals_a_float_would_misjudge() -> None:
    # 0.1 + 0.2 != 0.3 in floats; exact rationals have no such error.
    values = [Decimal("0.1"), Decimal("0.2"), Decimal("0.3")]
    _, adi, cv2 = classify(3, values, CFG)
    assert adi == 1
    mean = Fraction(1, 5)
    assert cv2 == (Fraction(1, 100) + Fraction(4, 100) + Fraction(9, 100)) / 3 / (mean * mean) - 1


# ---------------------------------------------------------------- flags and summary
def test_stockout_censoring_flags() -> None:
    # 5 usable days lack stock counts, 15 have them: 25% < one half, so detectable
    covered = profile_series(build(window(5) + [("p", 2)] * 15 + [("c", 4)] * 3), CFG)
    assert "censored_days_excluded" in covered.flags
    assert "stockouts_undetectable" not in covered.flags
    # exactly half lacking evidence is "at least half" (R5.3)
    half = profile_series(build(window(10) + [("p", 2)] * 10), CFG)
    assert "stockouts_undetectable" in half.flags
    blind = profile_series(build(window(25) + [("cm",)] * 2), CFG)
    assert {"stockouts_undetectable", "censored_days_excluded"} <= blind.flags


def test_recent_gap_needs_some_but_not_all_recent_days_masked() -> None:
    assert "recent_gap" in profile_series(build([*window(30), "m", 3, 3]), CFG).flags
    assert "recent_gap" not in profile_series(build(window(30)), CFG).flags
    # nothing recent at all is the stale gate, not a gap
    assert "recent_gap" not in profile_series(build(window(30) + ["m"] * 7), CFG).flags


def test_history_and_event_count_flags() -> None:
    short = profile_series(build(window(20)), CFG)
    assert "short_history" in short.flags  # 20 usable < 28
    assert "few_demand_events" not in short.flags  # 20 sale days >= 10
    long = profile_series(build(window(60)), CFG)
    assert "short_history" not in long.flags
    assert "few_demand_events" not in long.flags
    sparse = profile_series(build([0] * 40 + [5] * 3), CFG)
    assert "few_demand_events" in sparse.flags


def test_possibly_discontinued_compares_with_the_usual_gap_between_sales() -> None:
    # sold every 2 days, then nothing for 29 days: 29 > max(28, 4 * 2)
    steady = [3, 0] * 10 + [0] * 29
    assert "possibly_discontinued" in profile_series(build(steady), CFG).flags
    # the same silence is normal for an item that sells about monthly: 4 * 30 = 120 > 29
    slow = ([5] + [0] * 29) * 3 + [0] * 29
    assert "possibly_discontinued" not in profile_series(build(slow), CFG).flags


def test_zero_from_coverage_share_separates_claimed_zeros_from_zero_rows() -> None:
    profile = profile_series(build(["z", "z", 0, 4, 4, "z", *window(20)]), CFG)
    assert profile.zero_from_coverage_share == Fraction(3, 4)


def test_every_flag_has_text_and_a_severity() -> None:
    assert FLAGS
    for code, info in FLAGS.items():
        assert info.code == code
        assert info.text.endswith(".")
        assert isinstance(info.severity, Severity)
    assert FLAGS["params_default_unvalidated"].severity is Severity.CAUTION
    assert {c for c, i in FLAGS.items() if i.severity is Severity.DEGRADED} == {
        "exposure_window_only",
        "short_history",
        "few_demand_events",
        "fallback_used",
    }


def test_summary_is_json_safe() -> None:
    import json

    profile = profile_series(build(alternating(17, 3, 50, 16)), CFG)
    json.dumps(profile.summary(), allow_nan=False)


# ---------------------------------------------------------------- input hash (I-F7, I-F14)
def digest(tokens: list[Any], **kw: Any) -> str:
    return input_sha256(build(tokens, **kw), store_id=STORE, product_id=PRODUCT, horizon_days=14)


@pytest.mark.invariant("I-F14")
def test_input_hash_golden_value_is_pinned() -> None:
    # Changing the encoding invalidates every stored hash: bump INPUT_FORMAT instead.
    assert INPUT_FORMAT == "fcast-input-v1"
    assert digest([3, "m", ("c", 8), 0, "z"]) == GOLDEN


@pytest.mark.invariant("I-F7")
def test_replacing_a_missing_day_by_an_observed_zero_changes_the_hash() -> None:
    assert digest([3, "m", 4]) != digest([3, 0, 4])
    assert digest([3, "m", 4]) != digest([3, "z", 4])


@pytest.mark.invariant("I-F8")
def test_the_quantity_of_a_masked_day_is_not_part_of_the_input() -> None:
    assert digest([3, ("c", 8), 4]) == digest([3, ("c", 80), 4])
    assert digest([3, ("c", 8), 4]) == digest([3, ("cm",), 4])


def test_the_hash_depends_on_store_product_origin_horizon_and_exposure() -> None:
    series = build([3, 4, 5])
    base = input_sha256(series, store_id=STORE, product_id=PRODUCT, horizon_days=14)
    assert base != input_sha256(series, store_id=PRODUCT, product_id=PRODUCT, horizon_days=14)
    assert base != input_sha256(series, store_id=STORE, product_id=STORE, horizon_days=14)
    assert base != input_sha256(series, store_id=STORE, product_id=PRODUCT, horizon_days=7)
    moved = build([3, 4, 5], origin=ORIGIN + timedelta(days=1))
    assert base != input_sha256(moved, store_id=STORE, product_id=PRODUCT, horizon_days=14)
    windowed = build(
        [3, 4, 5],
        exposure=ExposureEvidence(ORIGIN - timedelta(days=400), ExposureBasis.WINDOW_ONLY),
    )
    assert base != input_sha256(windowed, store_id=STORE, product_id=PRODUCT, horizon_days=14)


def test_batch_provenance_includes_coverage_claims() -> None:
    series = build([3, "z", "m"])
    assert set(series.input_batch_ids()) == {SALES_BATCH, COVERAGE_BATCH}


# ---------------------------------------------------------------- the negative control
@pytest.mark.invariant("I-F7")
def test_axis_compression_changes_lags_and_the_equivalence_tests_would_catch_it() -> None:
    # A 7-day lag across a gap: correct lag_pairs pairs calendar days 7 apart.
    tokens = [1, 2, 3, "m", "m", 6, 7, 8, 9, 10, 11]
    view = build(tokens).view()
    correct = view.lag_pairs(7)
    compressed = compressed_lag_pairs(view, 7)
    assert correct != compressed
    # the dates that "lag 7" connects after compression are not 7 days apart
    usable = list(view.usable())
    wrong_gap = {usable[i + 7][0] - usable[i][0] for i in range(len(usable) - 7)}
    assert wrong_gap != {timedelta(days=7)}


# Derived independently from design 7.2 with plain hashlib and json (not from this code), then
# compared with the implementation. Do not regenerate it from the code under test.
GOLDEN = "8822758e983eb5d5ffd6fd6a6b03e251ed6c4cc45729e2b189e7639edba153b4"
