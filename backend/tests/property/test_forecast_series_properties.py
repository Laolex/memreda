"""Property tests of the calendar-indexed series (I-F1, I-F7, I-F8, I-F20, I-F21).

Series are generated with arbitrary gaps, censoring and zero runs. All data is synthetic.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.forecasting.domain.config import ForecastConfig
from memreda.forecasting.domain.gates import GATE_ORDER, ReasonCode, evaluate_gates
from memreda.forecasting.domain.hashing import input_sha256
from memreda.forecasting.domain.series import (
    DayState,
    ExposureBasis,
    ExposureEvidence,
    TrainingSeries,
    build_series,
    profile_series,
    window_only_exposure,
)
from tests.fixtures.synthetic.forecasting import (
    ORIGIN,
    PRODUCT,
    STORE,
    brute_force_lag_pairs,
    days_from_tokens,
    evidence_before_window,
)

CFG = ForecastConfig()

token = st.one_of(
    st.integers(0, 40),  # observed sales, including explicit zero rows
    st.just("z"),
    st.just("m"),
    st.just("m"),
    st.tuples(st.just("c"), st.integers(0, 40)),
    st.just(("cm",)),
    st.tuples(st.just("p"), st.integers(0, 40)),
)
tokens = st.lists(token, min_size=1, max_size=120)
gappy_tokens = st.lists(
    st.one_of(st.integers(0, 9), st.just("m"), st.just("z")), min_size=21, max_size=120
)


def make(
    tokens_: list[Any], origin: date = ORIGIN, exposure: ExposureEvidence | None = None
) -> TrainingSeries:
    built = build_series(
        days_from_tokens(tokens_, origin),
        origin=origin,
        base_unit="each",
        is_discrete=True,
        exposure=exposure or evidence_before_window(origin),
        config=CFG,
    )
    assert isinstance(built, TrainingSeries)
    return built


def digest(series: TrainingSeries) -> str:
    return input_sha256(series, store_id=STORE, product_id=PRODUCT, horizon_days=14)


# ---------------------------------------------------------------- calendar preservation
@pytest.mark.invariant("I-F7")
@given(tokens_=tokens)
def test_every_input_date_survives_with_a_state_in_order(tokens_: list[Any]) -> None:
    inputs = days_from_tokens(tokens_)
    series = make(tokens_)
    assert [d.date for d in series.days] == [d.date for d in inputs]
    assert len(series.days) == len(tokens_)
    counts = profile_series(series, CFG)
    assert (
        counts.n_usable + counts.n_missing + counts.n_censored + counts.n_pre_exposure
        == counts.window_days
    )


@pytest.mark.invariant("I-F7")
@given(tokens_=tokens)
def test_a_masked_day_never_carries_a_number(tokens_: list[Any]) -> None:
    for day in make(tokens_).days:
        assert (day.value is None) == (not day.state.usable)


@pytest.mark.invariant("I-F7")
@given(tokens_=tokens, shift=st.integers(0, 800))
def test_translating_every_date_changes_nothing_but_the_labels(
    tokens_: list[Any], shift: int
) -> None:
    """Any shift, including ones that are not multiples of 7, relabels weekdays only."""
    base = make(tokens_)
    moved = make(tokens_, origin=ORIGIN + timedelta(days=shift))
    assert [(d.state, d.value, d.censoring) for d in base.days] == [
        (d.state, d.value, d.censoring) for d in moved.days
    ]
    base_profile, moved_profile = profile_series(base, CFG), profile_series(moved, CFG)
    dateless = {"last_positive_date", "exposure_start"}
    assert {k: v for k, v in base_profile.summary().items() if k not in dateless} == {
        k: v for k, v in moved_profile.summary().items() if k not in dateless
    }
    assert base_profile.flags == moved_profile.flags
    assert evaluate_gates(base_profile, CFG) == evaluate_gates(moved_profile, CFG)
    # lags are measured in days, so they translate exactly
    for lag in (1, 7, 14):
        a = base.view().lag_pairs(lag)
        b = moved.view().lag_pairs(lag)
        assert [(x, y) for _, x, y in a] == [(x, y) for _, x, y in b]
        assert [d - ORIGIN for d, _, _ in a] == [
            d - (ORIGIN + timedelta(days=shift)) for d, _, _ in b
        ]
    # but the hash, which names the dates, does change
    if shift:
        assert digest(base) != digest(moved)


@pytest.mark.invariant("I-F7")
@given(tokens_=tokens)
def test_dense_and_sparse_representations_are_equivalent(tokens_: list[Any]) -> None:
    series = make(tokens_)
    dense, sparse = series.view(), series.sparse_view()
    assert list(dense.usable()) == list(sparse.usable())
    assert dense.n_usable == sparse.n_usable
    assert (dense.window_start, dense.origin) == (sparse.window_start, sparse.origin)
    assert dense.weekday_groups() == sparse.weekday_groups()
    probe = [dense.window_start + timedelta(days=i) for i in range(-3, len(series.days) + 3)]
    assert [dense.value_on(d) for d in probe] == [sparse.value_on(d) for d in probe]
    assert [dense.days_since(d) for d in probe] == [sparse.days_since(d) for d in probe]
    for lag in (1, 2, 7, 14, 28):
        assert dense.lag_pairs(lag) == sparse.lag_pairs(lag)


@pytest.mark.invariant("I-F7")
@given(tokens_=tokens, lag=st.integers(1, 30))
def test_lag_pairs_are_calendar_pairs_not_position_pairs(tokens_: list[Any], lag: int) -> None:
    series = make(tokens_)
    usable = {d: v for d, v in series.view().usable()}
    expected = brute_force_lag_pairs(usable, lag)
    assert series.view().lag_pairs(lag) == expected
    for day, _, _ in expected:
        assert (day + timedelta(days=lag)) in usable


@pytest.mark.invariant("I-F7")
@given(tokens_=tokens)
def test_weekday_groups_follow_the_calendar(tokens_: list[Any]) -> None:
    for weekday, pairs in make(tokens_).view().weekday_groups().items():
        assert all(d.weekday() == weekday for d, _ in pairs)
    total = sum(len(p) for p in make(tokens_).view().weekday_groups().values())
    assert total == make(tokens_).view().n_usable


# ---------------------------------------------------------------- masked-value irrelevance
@pytest.mark.invariant("I-F8")
@given(tokens_=tokens, new_quantity=st.integers(0, 10_000), data=st.data())
def test_changing_the_sales_on_a_censored_day_changes_nothing(
    tokens_: list[Any], new_quantity: int, data: st.DataObject
) -> None:
    censored = [i for i, t in enumerate(tokens_) if isinstance(t, tuple) and t[0] == "c"]
    if not censored:
        return
    i = data.draw(st.sampled_from(censored))
    changed = list(tokens_)
    changed[i] = ("c", new_quantity)
    a, b = make(tokens_), make(changed)
    assert a.days == b.days  # the dropped quantity leaves no trace, even in provenance fields
    assert digest(a) == digest(b)
    assert evaluate_gates(profile_series(a, CFG), CFG) == evaluate_gates(
        profile_series(b, CFG), CFG
    )


@pytest.mark.invariant("I-F7")
@given(
    tokens_=st.lists(st.one_of(st.integers(0, 9), st.just("m")), min_size=2, max_size=60),
    data=st.data(),
)
def test_a_missing_day_is_not_an_observed_zero(tokens_: list[Any], data: st.DataObject) -> None:
    gaps = [i for i, t in enumerate(tokens_) if t == "m"]
    if not gaps:
        return
    i = data.draw(st.sampled_from(gaps))
    as_zero = list(tokens_)
    as_zero[i] = 0
    a, b = make(tokens_), make(as_zero)
    assert a.days[i].state is DayState.MASKED_MISSING
    assert b.days[i].state is DayState.USABLE_ZERO
    assert digest(a) != digest(b)
    assert profile_series(a, CFG).n_usable + 1 == profile_series(b, CFG).n_usable


# ---------------------------------------------------------------- exposure
@pytest.mark.invariant("I-F20")
@given(tokens_=tokens)
def test_pre_exposure_masking_touches_only_zeros_before_the_first_evidence(
    tokens_: list[Any],
) -> None:
    inputs = days_from_tokens(tokens_)
    evidence = window_only_exposure(inputs)
    series = make(tokens_, exposure=evidence)
    for source, day in zip(inputs, series.days, strict=True):
        if day.state is DayState.MASKED_PRE_EXPOSURE:
            assert evidence.first_evidence_date is not None
            assert day.date < evidence.first_evidence_date
            assert source.quantity == 0  # only zero days are ever masked this way
    # nothing at or after the first evidence is masked as pre-exposure
    if evidence.first_evidence_date is not None:
        assert all(
            d.state is not DayState.MASKED_PRE_EXPOSURE
            for d in series.days
            if d.date >= evidence.first_evidence_date
        )
    # positive evidence found anywhere means that day itself is never masked as pre-exposure
    assert series.exposure.basis is ExposureBasis.WINDOW_ONLY


@pytest.mark.invariant("I-F20")
@given(tokens_=tokens)
def test_evidence_from_before_the_window_never_masks(tokens_: list[Any]) -> None:
    series = make(tokens_, exposure=evidence_before_window())
    assert series.exposure.days_masked == 0
    assert all(d.state is not DayState.MASKED_PRE_EXPOSURE for d in series.days)


# ---------------------------------------------------------------- gates
@pytest.mark.invariant("I-F21")
@given(tokens_=tokens)
def test_the_gate_reason_is_the_first_held_condition_in_ladder_order(tokens_: list[Any]) -> None:
    profile = profile_series(make(tokens_), CFG)
    result = evaluate_gates(profile, CFG)
    if result.reason is None:
        assert result.contributing == ()
        # passing every gate means the series meets every minimum
        assert profile.span >= CFG.min_span_days
        assert profile.recent_known > 0
        assert profile.n_usable >= CFG.min_usable_days
        assert profile.n_positive > 0
        return
    held_codes = [c.split(":")[0] for c in result.contributing]
    assert result.reason.value == held_codes[0]
    order = [g.value for g in GATE_ORDER]
    assert [order.index(c) for c in held_codes] == sorted(order.index(c) for c in held_codes)
    assert result.reason in GATE_ORDER
    assert result.reason not in (ReasonCode.MODEL_INELIGIBLE, ReasonCode.MODEL_FAILURE)


@pytest.mark.invariant("I-F21")
@given(n=st.integers(1, 120))
def test_an_all_missing_window_is_always_cold_start(n: int) -> None:
    result = evaluate_gates(profile_series(make(["m"] * n), CFG), CFG)
    assert result.reason is ReasonCode.COLD_START


@given(tokens_=tokens)
def test_profile_counts_are_consistent(tokens_: list[Any]) -> None:
    profile = profile_series(make(tokens_), CFG)
    assert profile.n_positive + profile.n_zero == profile.n_usable
    assert profile.n_known == profile.n_usable + profile.n_censored
    assert profile.span <= profile.window_days
    assert profile.recent_usable <= profile.recent_known <= profile.recent_days
    assert profile.recent_masked + profile.recent_usable == profile.recent_days
