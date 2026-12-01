"""Statistical verification of ``negbin`` (design 11.6 V5-V7, the task 14 gate). SYNTHETIC.

These are smaller versions of the full study in ``docs/reports/negbin-verification-synthetic.md``
(``make report-negbin``). Seeds are fixed, so each test is deterministic; the tolerances say how
often a correct model would fail by chance with a fresh seed.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy import stats

from tests.fixtures.synthetic.negbin import LEVELS, Process, phi_study, pit_study, sbc_ranks

N_DRAWS = 19
SBC: dict[str, object] = {
    "r": 2.5,
    "prior_a": 3.0,
    "prior_b": 4.0,
    "n_days": 30,
    "n_sims": 2000,
    "n_draws": N_DRAWS,
}


def sbc_pvalue(**kw: object) -> float:
    ranks = sbc_ranks(**{**SBC, "seed": 5, **kw})  # type: ignore[arg-type]
    return float(stats.chisquare(np.bincount(ranks, minlength=N_DRAWS + 1)).pvalue)


def test_v5_simulation_based_calibration_ranks_are_uniform() -> None:
    """Chi-square over 20 rank bins; a correct posterior fails p < 0.001 one time in 1000."""
    assert sbc_pvalue() > 1e-3


def test_v5_is_not_vacuous_a_posterior_that_forgets_r_is_detected() -> None:
    def forgot_r(
        r: float, w: float, s: float, *, prior_a: float, prior_b: float
    ) -> tuple[float, float]:
        return prior_a + w, prior_b + s

    assert sbc_pvalue(posterior=forgot_r) < 1e-6


CELLS = [Process(0.7, 0.6, weekday=True), Process(3.0, 1.5, weekday=True), Process(15.0, 0.1)]


@pytest.mark.parametrize("process", CELLS, ids=lambda p: f"m{p.m}-phi{p.phi}")
def test_v6_posterior_coverage_is_nominal_under_the_stated_process(process: Process) -> None:
    """1000 stationary series, one next-day target each, 7 levels. |z| < 4 per level: a
    calibrated model exceeds it with probability about 6e-5 per level (4e-4 per cell)."""
    study = pit_study(process, variant="posterior", n_series=1000, seed=int(process.m * 100))
    assert len(study.pits) >= 990  # rare typed failures (heavy tail, degenerate) are counted
    assert max(abs(z) for z in study.z_scores()) < 4, study.hit_rates()


def test_v6_negative_control_plan_b_under_covers_the_upper_tail() -> None:
    """The plug-in NB ignores level uncertainty, so its 95% quantile is too low (documented)."""
    study = pit_study(Process(3.0, 1.5, weekday=True), variant="plugin", n_series=1000, seed=300)
    z95 = study.z_scores()[LEVELS.index(0.95)]
    assert z95 < -3, study.hit_rates()


def test_v6_negative_control_a_recent_level_shift_shows_the_expected_under_coverage() -> None:
    """A2 (stationarity) broken: the level doubles over the last 14 days. The model weights the
    past, so its upper quantiles are too low. This is documented, not hidden."""
    shifted = Process(3.0, 0.6, weekday=True, shift=2.0)
    study = pit_study(shifted, variant="posterior", n_series=800, seed=77)
    z = study.z_scores()
    assert z[LEVELS.index(0.95)] < -4
    assert z[LEVELS.index(0.5)] < -4


def test_v7_the_dispersion_estimate_is_finite_and_tightens_with_more_data() -> None:
    """Consistency, not unbiasedness: the spread shrinks as the history lengthens. No number
    is asserted for the bias; the full study reports it."""
    short = phi_study(Process(3.0, 0.6, days=56), n_series=300, seed=11)
    long = phi_study(Process(3.0, 0.6, days=182), n_series=300, seed=11)
    for study in (short, long):
        assert np.isfinite([study.mean, study.median, study.sd]).all()
        assert study.failed == 0
    assert long.sd < short.sd
