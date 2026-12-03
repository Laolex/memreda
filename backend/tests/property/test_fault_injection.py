# ruff: noqa: E501 - test node ids and exact source snippets must stay unwrapped to match
"""Fault injection: tests of the tests (design 11.7, testing.md).

Each fault re-introduces a known class of bug into a COPY of ``src/`` (never the working tree)
and runs the invariant tests that must catch it in a subprocess. The fault "survives" if those
tests still pass, which means a test is missing. A control run of the unmodified copy must pass,
so a failure can only come from the fault.

Faults that need a database (silently dropping a product from a preview) run the integration
test and are skipped when PostgreSQL is not configured.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src"


@dataclass(frozen=True)
class Fault:
    name: str
    file: str  # relative to src/memreda
    old: str
    new: str
    detectors: tuple[str, ...]  # pytest node ids (relative to backend/) that must fail
    needs_db: bool = False


FAULTS = (
    Fault(
        "missing day read as an observed zero",
        "forecasting/domain/series.py",
        "    if day.status is InputStatus.MISSING:\n        return DayState.MASKED_MISSING, None",
        "    if day.status is InputStatus.MISSING:\n        return DayState.USABLE_ZERO, Decimal(0)",
        (
            "tests/property/test_forecast_series_properties.py::test_a_missing_day_is_not_an_observed_zero",
        ),
    ),
    Fault(
        "sales on a stockout day are used",
        "forecasting/domain/series.py",
        "        return DayState.MASKED_CENSORED, None  # the quantity is dropped here (I-F8)",
        "        if day.quantity is not None and day.quantity > 0:\n"
        "            return DayState.USABLE_POSITIVE, day.quantity\n"
        "        return DayState.MASKED_CENSORED, None",
        (
            "tests/property/test_forecast_series_properties.py::test_changing_the_sales_on_a_censored_day_changes_nothing",
        ),
    ),
    Fault(
        "time axis compressed: lags counted in positions, not days",
        "forecasting/domain/models/residual.py",
        "                tally = Counter(later - earlier for _, earlier, later in self._view.lag_pairs(lag))",
        "                _u = [v for _, v in self._view.usable()]\n"
        "                tally = Counter(_u[i + lag] - _u[i] for i in range(len(_u) - lag))",
        (
            "tests/unit/test_forecast_models.py::test_residuals_on_a_gappy_series_are_calendar_pairs_not_position_pairs",
        ),
    ),
    Fault(
        "weekday shifted after a gap (grouped by position)",
        "forecasting/domain/series.py",
        "    for day, value in pairs:\n        groups.setdefault(day.weekday(), []).append((day, value))",
        "    for position, (day, value) in enumerate(pairs):\n"
        "        groups.setdefault(position % 7, []).append((day, value))",
        (
            "tests/property/test_forecast_series_properties.py::test_weekday_groups_follow_the_calendar",
        ),
    ),
    Fault(
        "pre-exposure zeros kept while the count says they were masked",
        "forecasting/domain/series.py",
        "            state, value = DayState.MASKED_PRE_EXPOSURE, None\n            masked += 1",
        "            masked += 1",
        (
            "tests/unit/test_forecast_series.py::test_first_sale_inside_the_window_masks_only_covered_zeros_before_it",
        ),
    ),
    Fault(
        "one day after the origin leaks into a backtest fold",
        "evaluation/domain/rolling.py",
        "        prefix = list(full_days[start:end])",
        "        prefix = list(full_days[start : end + 1])",
        (
            "tests/unit/test_evaluation_rolling.py::test_rewriting_everything_after_an_origin_leaves_that_folds_forecasts_unchanged",
        ),
    ),
    Fault(
        "quantiles not sorted",
        "forecasting/domain/distributions.py",
        'object.__setattr__(self, "_quantiles", tuple(self._locate(level) for level in LEVELS))',
        'object.__setattr__(self, "_quantiles", tuple(reversed([self._locate(level) for level in LEVELS])))',
        (
            "tests/unit/test_forecast_distributions.py::test_a_uniform_five_point_sample_has_the_expected_grid",
        ),
    ),
    Fault(
        "fractional quantities rounded to whole units",
        "forecasting/domain/models/residual.py",
        "            candidate = base + residual\n",
        "            candidate = (base + residual).to_integral_value()\n",
        # Found by this suite: two whole-number tests let this fault survive, so a test on
        # fractional (kg) data was added.
        (
            "tests/unit/test_forecast_models.py::test_residual_models_keep_fractional_quantities_exactly",
        ),
    ),
    Fault(
        "the baseline is dropped",
        "forecasting/domain/policy.py",
        "    baseline = _run_role(\n        Role.BASELINE, policy.baseline_candidates, frozenset({primary.model_id}), ctx\n    )",
        "    return SeriesForecast(gate, primary, None)\n"
        "    baseline = _run_role(\n        Role.BASELINE, policy.baseline_candidates, frozenset({primary.model_id}), ctx\n    )",
        (
            "tests/unit/test_forecast_policy.py::test_a_healthy_series_gets_a_primary_and_a_distinct_baseline",
        ),
    ),
    Fault(
        "WAPE as a mean of per-target ratios",
        "evaluation/domain/metrics.py",
        "        wape=ratio_metric(sum_abs, total_actual, n),",
        "        wape=Metric(sum((e / a if a else Fraction(0) for e, a in zip(abs_errors, actuals, strict=True)), Fraction(0)) / n, None, n),",
        (
            "tests/unit/test_evaluation_metrics.py::test_aggregates_are_ratios_of_sums_not_means_of_ratios",
        ),
    ),
    Fault(
        "a zero denominator reported as zero",
        "evaluation/domain/metrics.py",
        "        return Metric(None, REASON_ZERO_ACTUALS, n)\n    return Metric(numerator / denominator, None, n)",
        "        return Metric(Fraction(0), None, n)\n    return Metric(numerator / denominator, None, n)",
        (
            "tests/unit/test_evaluation_metrics.py::test_a_zero_denominator_is_undefined_with_a_reason_never_zero",
        ),
    ),
    Fault(
        "censored actuals mixed into the comparison",
        "evaluation/domain/compare.py",
        "    return [t for t in targets if t.stratum in HEADLINE]",
        "    return list(targets)",
        (
            "tests/unit/test_evaluation_compare.py::test_censored_and_missing_targets_never_enter_a_comparison",
        ),
    ),
    Fault(
        "an ineligible model is run anyway",
        "forecasting/domain/policy.py",
        "        if not verdict.eligible:",
        "        if False:",
        ("tests/unit/test_forecast_policy.py::test_an_ineligible_model_is_asked_but_never_run",),
    ),
    Fault(
        "a not-produced product silently left out of a preview",
        "application/forecasting.py",
        "            for product in products\n        )\n        comparison = (",
        "            for product in products\n        )\n"
        "        previews = tuple(p for p in previews if p.produced)\n"
        "        comparison = (",
        (
            "tests/integration/test_forecast_preview.py::test_every_requested_product_appears_once_in_order_whatever_its_outcome",
        ),
        needs_db=True,
    ),
    Fault(
        "count quantile one step too high",
        "forecasting/domain/families.py",
        'return Decimal(int(np.searchsorted(table, target, side="left")))',
        'return Decimal(int(np.searchsorted(table, target, side="left")) + 1)',
        (
            "tests/property/test_forecast_family_properties.py::test_count_quantiles_follow_the_cdf_definition",
        ),
    ),
    Fault(
        "vector stream mixer differs from the scalar stream",
        "core/random_np.py",
        "    x ^= x >> np.uint64(27)",
        "    x ^= x >> np.uint64(28)",
        (
            "tests/unit/test_random_np.py::test_the_vector_stream_equals_the_scalar_stream_bit_for_bit",
        ),
    ),
    Fault(
        "negbin weights by position, not calendar distance",
        "forecasting/domain/models/negbin.py",
        "    weights = [2.0 ** (-(origin - day).days / half_life) for day, _ in pairs]",
        "    weights = [2.0 ** (-(len(pairs) - 1 - i) / half_life) for i, _ in enumerate(pairs)]",
        (
            "tests/unit/test_forecast_negbin.py::test_weights_follow_calendar_distance_so_a_gap_changes_them",
        ),
    ),
    Fault(
        "negbin dispersion without the leverage correction",
        "forecasting/domain/models/negbin.py",
        "        k = fit.n_eff / (fit.n_eff - 1.0)",
        "        k = 1.0",
        (
            "tests/unit/test_forecast_negbin.py::test_parameters_by_hand_on_a_tiny_unweighted_series",
        ),
    ),
    Fault(
        "negbin heavy-tail guard removed",
        "forecasting/domain/models/negbin.py",
        "        if not a > MIN_A:",
        "        if not a > 2.0:",
        (
            "tests/unit/test_forecast_negbin.py::test_heavy_overdispersion_on_little_data_is_a_typed_heavy_tail_failure",
        ),
    ),
    Fault(
        "negbin level posterior forgets r",
        "forecasting/domain/models/negbin.py",
        "    return prior_a + r * w_total, prior_b + s_total",
        "    return prior_a + w_total, prior_b + s_total",
        (
            "tests/property/test_negbin_verification.py::test_v5_simulation_based_calibration_ranks_are_uniform",
        ),
    ),
    Fault(
        "tsb occurrence weights by position, not calendar distance",
        "forecasting/domain/models/tsb_empirical.py",
        "    for day, value in view.usable():\n        weight = keep ** (view.origin - day).days",
        "    usable = list(view.usable())\n"
        "    for i, (day, value) in enumerate(usable):\n"
        "        weight = keep ** (len(usable) - 1 - i)",
        (
            "tests/unit/test_forecast_tsb.py::test_masked_days_lower_the_occurrence_weight_by_calendar_distance",
        ),
    ),
    Fault(
        "tsb size weights favour the oldest sale",
        "forecasting/domain/models/tsb_empirical.py",
        "    for rank, value in enumerate(reversed(positives)):",
        "    for rank, value in enumerate(positives):",
        ("tests/unit/test_forecast_tsb.py::test_occurrence_and_sizes_by_hand",),
    ),
    Fault(
        "negbin window reuses one uniform for every day",
        "forecasting/domain/models/negbin.py",
        'u = uniform_array(rng.spawn("win", "day", days[col].horizon_step), 0, n)',
        'u = uniform_array(rng.spawn("win", "day", 1), 0, n)',
        (
            "tests/unit/test_forecast_windows.py::test_negbin_window_moments_equal_the_shared_level_oracle",
        ),
    ),
    Fault(
        "tsb window reuses one uniform for every day",
        "forecasting/domain/models/tsb_empirical.py",
        'u = uniform_array(rng.spawn("win", "day", day.horizon_step), 0, n)',
        'u = uniform_array(rng.spawn("win", "day", 1), 0, n)',
        (
            "tests/unit/test_forecast_windows.py::test_tsb_window_moments_equal_the_beta_binomial_oracle_with_fixed_sizes",
        ),
    ),
    Fault(
        "window day stream keyed by the horizon length",
        "forecasting/domain/models/negbin.py",
        'u = uniform_array(rng.spawn("win", "day", days[col].horizon_step), 0, n)',
        'u = uniform_array(rng.spawn("win", "day", days[col].horizon_step, len(days)), 0, n)',
        (
            "tests/unit/test_forecast_windows.py::test_windows_grow_with_k_and_do_not_change_when_the_horizon_grows",
        ),
    ),
    Fault(
        "a missing model_params stored as JSON null instead of SQL NULL",
        "forecasting/persistence/tables.py",
        '    Column("model_params", JSONB(none_as_null=True)),',
        '    Column("model_params", JSONB),',
        (
            "tests/integration/test_forecast_schema.py::test_a_run_of_a_test_only_policy_is_stored_and_read_back_exactly",
        ),
        needs_db=True,
    ),
    Fault(
        "stored series read back in a different order",
        "forecasting/persistence/repository.py",
        "                .order_by(s.position)",
        "                .order_by(s.id)",
        (
            "tests/integration/test_forecast_schema.py::test_a_run_of_a_test_only_policy_is_stored_and_read_back_exactly",
        ),
        needs_db=True,
    ),
    Fault(
        "missing model params stored as JSON null",
        "forecasting/persistence/tables.py",
        '    Column("model_params", JSONB(none_as_null=True)),  # SQL NULL, never JSON null',
        '    Column("model_params", JSONB),',
        (
            "tests/integration/test_forecast_schema.py::test_a_run_of_a_test_only_policy_is_stored_and_read_back_exactly",
        ),
        needs_db=True,
    ),
    Fault(
        "chain check ignores which model was selected",
        "forecasting/domain/policy.py",
        "    if selected and chain[selected[0]].model_id != model_id:",
        "    if False:",
        ("tests/unit/test_forecast_records.py::test_chains_that_break_the_semantics_are_refused",),
    ),
    Fault(
        "chain candidates compared as a set, not in order",
        "forecasting/domain/policy.py",
        "    if candidates is not None and ids != list(candidates):",
        "    if candidates is not None and sorted(ids) != sorted(candidates):",
        (
            "tests/unit/test_forecast_records.py::test_a_chain_with_the_right_candidates_in_the_wrong_order_is_refused",
        ),
    ),
    Fault(
        "a reused key is answered without comparing request fingerprints",
        "application/forecasting.py",
        "    if existing.request_sha256 != fingerprint:",
        "    if False:",
        (
            "tests/integration/test_forecast_runs.py::test_the_same_key_with_another_body_is_a_409_and_stores_nothing",
        ),
        needs_db=True,
    ),
    Fault(
        "a retry recomputes instead of returning the stored run",
        "application/forecasting.py",
        "        if existing is not None:",
        "        if False:",
        (
            "tests/integration/test_forecast_runs.py::test_the_same_key_and_body_returns_the_stored_run_without_computing",
        ),
        needs_db=True,
    ),
    Fault(
        "the loser of a race returns the winner without comparing fingerprints",
        "application/forecasting.py",
        "RunOutcome(_same_request(winner, fingerprint), created=False)",
        "RunOutcome(winner, created=False)",
        (
            "tests/integration/test_forecast_runs.py::test_concurrent_submissions_of_one_key_with_different_bodies_keep_the_winner_only",
        ),
        needs_db=True,
    ),
    Fault(
        "a class B request answered with class A",
        "application/backtests.py",
        "        class_b = request.evidence_class is EvidenceClass.B_KNOWLEDGE_TIME_REPLAY",
        "        class_b = False",
        (
            "tests/integration/test_backtests.py::test_class_b_on_history_loaded_at_once_is_refused_and_never_answered_with_class_a",
        ),
        needs_db=True,
    ),
    Fault(
        "class B training read with what is known now",
        "application/backtests.py",
        "            train = read_day_inputs(tx.ingestion, store.id, ids, start, origin, k_origin)",
        "            train = read_day_inputs(tx.ingestion, store.id, ids, start, origin, knowledge)",
        (
            "tests/integration/test_backtests_replay.py::test_each_origin_is_replayed_with_what_was_known_then",
        ),
        needs_db=True,
    ),
    Fault(
        "class B actuals read with what is known now",
        "application/backtests.py",
        "                origin + timedelta(days=horizon), k_actuals,",
        "                origin + timedelta(days=horizon), knowledge,",
        (
            "tests/integration/test_backtests_replay.py::test_each_origin_is_replayed_with_what_was_known_then",
        ),
        needs_db=True,
    ),
)


def _db_configured() -> bool:
    return bool(os.environ.get("MEMREDA_DB_APP_PASSWORD"))


def _copy_src(tmp_path: Path) -> Path:
    target = tmp_path / "src"
    shutil.copytree(SRC, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def _run(src: Path, node_ids: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(src), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *node_ids],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )


def test_the_subprocess_imports_the_mutable_copy_and_passes_unmodified(tmp_path: Path) -> None:
    """Control: the copy is what runs, and without a fault every detector passes."""
    src = _copy_src(tmp_path)
    probe = subprocess.run(
        [sys.executable, "-c", "import memreda; print(memreda.__file__)"],
        env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe.stdout.strip().startswith(str(src))
    detectors = tuple(d for f in FAULTS if not f.needs_db for d in f.detectors)
    result = _run(src, detectors)
    assert result.returncode == 0, result.stdout[-3000:]


@pytest.mark.parametrize("fault", FAULTS, ids=[f.name for f in FAULTS])
def test_every_injected_fault_is_caught(fault: Fault, tmp_path: Path) -> None:
    if fault.needs_db and not _db_configured():
        pytest.skip("needs PostgreSQL settings (make db-up and .env)")
    src = _copy_src(tmp_path)
    target = src / "memreda" / fault.file
    original = target.read_text()
    assert original.count(fault.old) == 1, f"the fault no longer matches the code: {fault.name}"
    target.write_text(original.replace(fault.old, fault.new))
    result = _run(src, fault.detectors)
    assert result.returncode != 0, (
        f"fault survived ({fault.name}): {', '.join(fault.detectors)} still pass\n"
        + result.stdout[-2000:]
    )
    # It must fail as a test failure, not because the mutated code could not be imported.
    summary = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    assert " failed" in f" {summary}", result.stdout[-2000:]
    assert " error" not in f" {summary}", result.stdout[-2000:]
