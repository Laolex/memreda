"""Stored-record rules on the Python side (task 18). The database enforces them again; see
``tests/integration/test_forecast_schema.py``. Synthetic data only."""

from __future__ import annotations

from uuid import uuid4

import pytest

from memreda.forecasting.domain.policy import InvalidChain, validate_chain
from memreda.forecasting.domain.records import InvalidRecord
from tests.fixtures.synthetic.forecast_records import (
    FAILED,
    INELIGIBLE,
    NOT_APPLICABLE,
    NOT_TRIED,
    SELECTED,
    SKIPPED,
    TEST_TSB_FIRST,
    chain,
    run,
    series,
)


def test_each_status_means_one_thing_and_a_full_chain_is_accepted() -> None:
    full = chain(
        ("negbin", NOT_APPLICABLE, ("rule:class_not_smooth",)),
        ("seasonal_naive", INELIGIBLE, ("too_few_usable_days",)),
        ("tsb_empirical", FAILED, ("numeric_error",)),
        ("naive", SKIPPED, ("same_model_as_primary",)),
        ("historical_mean", SELECTED, ()),
        ("croston", NOT_TRIED, ("eligible",)),
    )
    validate_chain(full, produced=True, model_id="historical_mean", requested_model="negbin",
                   candidates=[e.model_id for e in full])  # fmt: skip


@pytest.mark.parametrize(
    ("entries", "produced", "model"),
    [
        ((), False, None),
        ((("a", SELECTED, ()), ("b", SELECTED, ())), True, "a"),
        ((("a", NOT_TRIED, ()), ("b", SELECTED, ())), True, "b"),
        ((("a", SELECTED, ()), ("b", INELIGIBLE, ())), True, "a"),  # only not_tried may follow
        ((("a", SELECTED, ()),), True, "b"),
        ((("a", INELIGIBLE, ()),), True, "a"),
        ((("a", SELECTED, ()),), False, None),
        ((("a", SELECTED, ()), ("a", NOT_TRIED, ())), True, "a"),
    ],
)
def test_chains_that_break_the_semantics_are_refused(
    entries: tuple[tuple[str, object, tuple[str, ...]], ...], produced: bool, model: str | None
) -> None:
    with pytest.raises(InvalidChain):
        validate_chain(chain(*entries), produced=produced, model_id=model, requested_model="a")  # type: ignore[arg-type]


def test_a_chain_must_name_every_candidate_of_the_policy_when_they_are_given() -> None:
    partial = chain(("tsb_empirical", SELECTED, ()))
    with pytest.raises(InvalidChain, match="every candidate"):
        validate_chain(partial, produced=True, model_id="tsb_empirical",
                       requested_model="tsb_empirical",
                       candidates=TEST_TSB_FIRST.primary_candidates)  # fmt: skip


def test_records_refuse_inconsistent_outcomes_windows_and_counts() -> None:
    product = uuid4()
    with pytest.raises(InvalidRecord, match="reason code"):
        series(product, reason_code="model_failure")
    with pytest.raises(InvalidRecord, match="windows"):
        series(product, windows_unavailable_reason="deferred_performance")  # but windows given
    with pytest.raises(InvalidRecord, match="unknown"):
        series(product, with_windows=False, windows_unavailable_reason="too_slow")
    primary = series(product)
    with pytest.raises(InvalidRecord, match="baseline"):
        run(uuid4(), (primary,))  # a produced primary needs its baseline row
    baseline = series(product, role="baseline", model="historical_mean", with_windows=False)
    with pytest.raises(InvalidRecord, match="policy"):
        run(uuid4(), (primary, baseline), policy_id="rule_v1")
    with pytest.raises(InvalidRecord, match="status"):
        run(uuid4(), (primary, baseline), status="completed_with_failures")
