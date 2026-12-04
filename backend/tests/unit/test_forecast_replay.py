"""Replay comparison (design 7.4, R13.6; task 20). SYNTHETIC records only.

The verdict a ``verify`` call returns comes from ``compare_runs``; these tests pin each rule
without a database. The end-to-end replay is in ``tests/integration/test_forecast_verify.py``.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.forecasting.api import (
    RELATIVE_TOLERANCE,
    ReplayResult,
    RunRecord,
    SeriesRecord,
    compare_runs,
    run_sha256,
)
from tests.fixtures.synthetic.forecast_records import run, series

STORE = uuid4()


def sealed(record: RunRecord) -> RunRecord:
    """The record with a correct integrity hash, as a stored run always has."""
    return replace(record, run_sha256=run_sha256(record))


def stored_run(*, discrete: bool = True) -> RunRecord:
    a, b = uuid4(), uuid4()
    rows = (
        series(a, is_discrete=discrete),
        series(a, role="baseline", model="historical_mean", is_discrete=discrete),
        series(b, produced=False),
    )
    return sealed(run(STORE, rows))


def with_series(record: RunRecord, index: int, **changes: object) -> RunRecord:
    rows = list(record.series)
    rows[index] = replace(rows[index], **changes)  # type: ignore[arg-type]
    return replace(record, series=tuple(rows))


def with_first_point(record: RunRecord, **changes: object) -> RunRecord:
    s: SeriesRecord = record.series[0]
    point = replace(s.points[0], **changes)  # type: ignore[arg-type]
    return with_series(record, 0, points=(point, *s.points[1:]))


OTHER_PLATFORM = {"python": "3.13", "numpy": "2.6.0", "scipy": "1.19.0"}


def test_the_same_record_matches() -> None:
    stored = stored_run()
    verdict = compare_runs(stored, replace(stored, id=uuid4()))
    assert verdict.result is ReplayResult.MATCH
    assert verdict.first_difference is None
    assert not verdict.platform_differs
    assert verdict.series_compared == 3


def test_a_stored_record_changed_after_the_write_is_a_mismatch_even_if_hashes_agree() -> None:
    stored = stored_run()
    tampered = with_first_point(stored, mean_base_qty=Decimal("99"))  # run_sha256 not resealed
    verdict = compare_runs(tampered, stored)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field == "run_sha256"


def test_a_different_output_on_the_same_platform_is_a_mismatch() -> None:
    stored = stored_run()
    again = with_series(stored, 0, output_sha256="99" * 32)
    verdict = compare_runs(stored, again)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field.endswith("/primary].output_sha256")


def test_another_platform_within_tolerance_matches_within_tolerance() -> None:
    stored = stored_run()
    mean = stored.series[0].points[0].mean_base_qty  # 2.5
    nudged = mean * (1 + RELATIVE_TOLERANCE / 2)
    again = with_first_point(stored, mean_base_qty=nudged)
    again = replace(with_series(again, 0, output_sha256="99" * 32), platform=OTHER_PLATFORM)
    verdict = compare_runs(stored, again)
    assert verdict.result is ReplayResult.MATCH_WITHIN_TOLERANCE
    assert verdict.platform_differs


def test_another_platform_beyond_tolerance_is_a_mismatch_naming_the_value() -> None:
    stored = stored_run()
    mean = stored.series[0].points[0].mean_base_qty
    again = with_first_point(stored, mean_base_qty=mean * (1 + RELATIVE_TOLERANCE * 3))
    again = replace(with_series(again, 0, output_sha256="99" * 32), platform=OTHER_PLATFORM)
    verdict = compare_runs(stored, again)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field.endswith(".points[0].mean_base_qty")
    assert verdict.first_difference.stored == "2.5"


def test_integer_quantiles_of_a_discrete_series_must_agree_exactly() -> None:
    stored = stored_run(discrete=True)
    qs = list(stored.series[0].points[0].quantiles)
    qs[4] += 1
    again = with_first_point(stored, quantiles=tuple(qs))
    again = replace(with_series(again, 0, output_sha256="99" * 32), platform=OTHER_PLATFORM)
    verdict = compare_runs(stored, again)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field.endswith(".points[0].q0.50")


@pytest.mark.invariant("I-D11")
def test_a_different_input_is_a_mismatch_on_any_platform() -> None:
    """A different input means the as-of read or the adapter changed; no tolerance applies."""
    stored = stored_run()
    again = replace(with_series(stored, 0, input_sha256="77" * 32), platform=OTHER_PLATFORM)
    verdict = compare_runs(stored, again)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field.endswith("/primary].input_sha256")


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"config_sha256": "11" * 32}, "config_sha256"),
        ({"content_sha256": "22" * 32}, "content_sha256"),
    ],
)
def test_configuration_and_content_are_compared_exactly(change: dict[str, str], field: str) -> None:
    stored = stored_run()
    verdict = compare_runs(stored, replace(stored, **change))  # type: ignore[arg-type]
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field == field


def test_a_missing_or_extra_series_is_a_mismatch() -> None:
    stored = stored_run()
    a = stored.series[0].product_id
    only_a = run(
        STORE, stored.series[:2], series_requested=1, series_produced=1, status="completed"
    )
    verdict = compare_runs(stored, only_a)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.stored == "present"
    assert verdict.first_difference.recomputed is None
    verdict = compare_runs(sealed(only_a), stored)
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.recomputed == "present"
    assert str(a) not in verdict.first_difference.field  # the extra one is the other product


def test_an_outcome_change_is_a_mismatch_before_any_number() -> None:
    stored = stored_run()
    b = stored.series[2].product_id
    rows = (*stored.series[:2], series(b), series(b, role="baseline", model="historical_mean"))
    again = run(STORE, rows, series_produced=2, status="completed")
    verdict = compare_runs(stored, again)
    assert verdict.first_difference is not None
    assert verdict.first_difference.field == f"series[{b}/primary].outcome"


@given(st.integers(min_value=1, max_value=10**6), st.integers(min_value=-999, max_value=999))
def test_the_tolerance_is_relative_at_one_millionth(base: int, permille: int) -> None:
    """Any relative change below one millionth is accepted on another platform (the rejection
    side is pinned by the beyond-tolerance test above)."""
    stored = stored_run(discrete=False)
    mean = Decimal(base) / 7
    stored = sealed(with_first_point(stored, mean_base_qty=mean))
    change = RELATIVE_TOLERANCE * Decimal(permille) / 1000
    again = with_first_point(stored, mean_base_qty=mean * (1 + change))
    again = replace(with_series(again, 0, output_sha256="99" * 32), platform=OTHER_PLATFORM)
    result = compare_runs(stored, again).result
    assert result is ReplayResult.MATCH_WITHIN_TOLERANCE
