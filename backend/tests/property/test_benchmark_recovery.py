"""The task 17 benchmark's recovery checks on a small fixed-seed run (SYNTHETIC data).

The full benchmark (40 series per regime, all regimes) is ``make report-benchmark``. Here the
regimes are those whose checks have wide margins at 6 series, so a pass is not luck.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.fixtures.synthetic.benchmark import REGIMES, recovery_failures, run_regime, summarize

SUBSET = ("censored", "gappy", "level_shift", "lumpy", "closed_sundays")


@pytest.fixture(scope="module")
def summaries() -> list[dict[str, Any]]:
    chosen = [r for r in REGIMES if r.name in SUBSET]
    return [summarize(run_regime(r, n_series=6, seed=3), n_resamples=0, seed=3) for r in chosen]


@pytest.mark.invariant("I-E3")
@pytest.mark.invariant("I-E4")
@pytest.mark.invariant("I-E8")
def test_the_recovery_checks_hold(summaries: list[dict[str, Any]]) -> None:
    assert recovery_failures(summaries) == []


def test_every_model_is_reported_for_every_regime_with_its_dataset_hash(
    summaries: list[dict[str, Any]],
) -> None:
    for s in summaries:
        assert len(s["dataset_sha256"]) == 64
        assert set(s["models"]) == {
            "seasonal_naive",
            "historical_mean",
            "naive",
            "negbin",
            "tsb_empirical",
        }


def test_negbin_fails_on_every_fold_of_a_store_closed_on_sundays(
    summaries: list[dict[str, Any]],
) -> None:
    """Known, open (tasks.md, task 14): a weekday group of claimed zeros is degenerate_level.
    If this changes, the design decision on closed days has been made; update this test."""
    negbin = next(s for s in summaries if s["regime"] == "closed_sundays")["models"]["negbin"]
    assert negbin["folds_scored"] == 0
    assert negbin["unavailable"] == {"failed:degenerate_level": negbin["folds"]}


def test_the_benchmark_is_reproducible() -> None:
    regime = next(r for r in REGIMES if r.name == "lumpy")
    a, b = run_regime(regime, n_series=2, seed=9), run_regime(regime, n_series=2, seed=9)
    assert a.dataset_sha256 == b.dataset_sha256
    assert [r.targets for r in a.results] == [r.targets for r in b.results]
    assert run_regime(regime, n_series=2, seed=10).dataset_sha256 != a.dataset_sha256
