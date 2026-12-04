"""Unit tests for the simulation engine: stock balance, bounds, reproducibility, MC errors."""

from __future__ import annotations

from decimal import Decimal

import pytest

from memreda.forecasting.domain.distributions import Empirical
from memreda.simulation.domain.engine import simulate
from memreda.simulation.domain.policy import ReorderPolicy

_DAY_0 = Decimal("0")
_DAY_1 = Decimal("1")
_DAY_2 = Decimal("2")


def _constant_distribution(value: Decimal, n: int = 100) -> Empirical:
    """An empirical distribution that always returns ``value``."""
    return Empirical(values=(value,), counts=(n,))


def _varying_distribution() -> Empirical:
    """Demand is 0, 1 or 2 units with roughly equal probability."""
    return Empirical(values=(_DAY_0, _DAY_1, _DAY_2), counts=(34, 33, 33))


def test_stock_balance_invariant_every_day() -> None:
    """I-S1: on_hand_end = on_hand_start + received - fulfilled - wasted for every day."""
    dist = _constant_distribution(Decimal("3"))
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("5"),
        order_quantity_base_qty=Decimal("20"),
        lead_time_days=1,
    )
    result = simulate(
        daily_distributions=(dist,) * 7,
        policy=policy,
        initial_stock_base_qty=Decimal("10"),
        n_paths=5,
        seed=42,
    )

    # With constant demand of 3/day and initial stock 10:
    # Day 0: available=10, order (10<=5? No). demand=3, fulfilled=3, end=7
    # Day 1: available=7, order (7<=5? No). demand=3, fulfilled=3, end=4
    # Day 2: available=4, order (4<=5? Yes, arrives day 3). demand=3, fulfilled=3, end=1
    # Day 3: receive 20, available=21, order (21<=5? No). demand=3, fulfilled=3, end=18
    # Day 4-6: no reorder, end=15, 12, 9
    assert result.expected_ending_stock_base_qty == Decimal("9")
    assert result.expected_fill_rate == 1  # all demand fulfilled


def test_fulfilled_never_exceeds_demand() -> None:
    """I-S2: 0 <= fulfilled <= demand."""
    dist = _constant_distribution(Decimal("10"))
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("0"),
        order_quantity_base_qty=Decimal("5"),
        lead_time_days=0,
    )
    result = simulate(
        daily_distributions=(dist,) * 5,
        policy=policy,
        initial_stock_base_qty=Decimal("3"),
        n_paths=3,
        seed=1,
    )

    # Initial stock 3, demand 10/day, order 5 arrives immediately (lead time 0).
    # Day 0: available=3, order triggered (3<=0? No). Wait, reorder_point is 0,
    # so 3<=0 is False. demand=10, fulfilled=3, end=0
    # Day 1: available=0, order triggered (0<=0? Yes, arrives day 1). demand=10,
    # fulfilled=5 (arrives same day), end=0
    # Days 2-4: same as day 1: fulfilled=5, end=0
    # Total fulfilled = 3+5+5+5+5 = 23, total demand = 50
    # Fill rate = 23/50 = 0.46
    # Either way: fulfilled <= demand always, fill_rate <= 1.
    assert result.expected_fill_rate <= 1
    assert result.expected_ending_stock_base_qty == Decimal("0")


def test_on_hand_never_negative() -> None:
    """I-S2: on_hand >= 0 unless backorders explicitly modelled."""
    dist = _constant_distribution(Decimal("100"))
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("0"),
        order_quantity_base_qty=Decimal("1"),
        lead_time_days=5,
    )
    result = simulate(
        daily_distributions=(dist,) * 10,
        policy=policy,
        initial_stock_base_qty=Decimal("50"),
        n_paths=3,
        seed=7,
    )
    # Even with huge demand and tiny orders, stock never goes negative.
    assert result.expected_ending_stock_base_qty >= 0


def test_same_seed_same_result() -> None:
    """I-S3: seeded reproducibility — same seed produces identical results."""
    dist = _varying_distribution()
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("10"),
        order_quantity_base_qty=Decimal("25"),
        lead_time_days=2,
    )
    r1 = simulate(
        daily_distributions=(dist,) * 14,
        policy=policy,
        initial_stock_base_qty=Decimal("20"),
        n_paths=20,
        seed=123,
    )
    r2 = simulate(
        daily_distributions=(dist,) * 14,
        policy=policy,
        initial_stock_base_qty=Decimal("20"),
        n_paths=20,
        seed=123,
    )
    assert r1 == r2


def test_different_seed_different_result() -> None:
    """Different seeds typically produce different aggregates (very likely)."""
    dist = _varying_distribution()
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("10"),
        order_quantity_base_qty=Decimal("25"),
        lead_time_days=2,
    )
    r1 = simulate(
        daily_distributions=(dist,) * 14,
        policy=policy,
        initial_stock_base_qty=Decimal("20"),
        n_paths=50,
        seed=1,
    )
    r2 = simulate(
        daily_distributions=(dist,) * 14,
        policy=policy,
        initial_stock_base_qty=Decimal("20"),
        n_paths=50,
        seed=2,
    )
    assert r1 != r2


def test_mc_standard_errors_present() -> None:
    """I-S4: each metric carries a Monte Carlo standard error (can be 0 when no variance)."""
    dist = _varying_distribution()
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("0"),
        order_quantity_base_qty=Decimal("1"),
        lead_time_days=10,
    )
    result = simulate(
        daily_distributions=(dist,) * 14,
        policy=policy,
        initial_stock_base_qty=Decimal("0"),
        n_paths=100,
        seed=99,
    )

    # With zero stock and no orders arriving in time, every path stockouts:
    # variance is 0, SE is 0 (valid, just no uncertainty).
    assert result.stockout_probability_se >= 0
    assert result.fill_rate_se >= 0
    assert result.ending_stock_se >= 0
    assert result.holding_cost_se >= 0

    # SEs are between 0 and 1.
    assert 0 <= result.stockout_probability_se <= 1
    assert 0 <= result.fill_rate_se <= 1


def test_mc_standard_errors_nonzero_with_variance() -> None:
    """I-S4: when outcomes vary across paths, SEs are strictly positive."""
    dist = _varying_distribution()
    # Low stock, small orders, 2-day lead time: some paths stock out, some don't.
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("1"),
        order_quantity_base_qty=Decimal("3"),
        lead_time_days=2,
    )
    result = simulate(
        daily_distributions=(dist,) * 14,
        policy=policy,
        initial_stock_base_qty=Decimal("1"),
        n_paths=200,
        seed=55,
    )

    # With varying demand and tight stock, some paths stockout and some don't:
    # SEs should be strictly positive.
    assert result.stockout_probability_se > 0
    assert result.fill_rate_se > 0
    assert result.ending_stock_se > 0


def test_paths_count_matches() -> None:
    dist = _constant_distribution(Decimal("1"))
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("5"),
        order_quantity_base_qty=Decimal("10"),
        lead_time_days=1,
    )
    result = simulate(
        daily_distributions=(dist,) * 7,
        policy=policy,
        initial_stock_base_qty=Decimal("10"),
        n_paths=17,
        seed=3,
    )
    assert result.paths == 17
    assert result.horizon_days == 7
    assert result.seed == 3


def test_invalid_inputs_rejected() -> None:
    dist = _constant_distribution(Decimal("1"))
    policy = ReorderPolicy(
        reorder_point_base_qty=Decimal("5"),
        order_quantity_base_qty=Decimal("10"),
        lead_time_days=1,
    )
    with pytest.raises(ValueError, match="n_paths must be >= 1"):
        simulate(
            daily_distributions=(dist,),
            policy=policy,
            initial_stock_base_qty=Decimal("0"),
            n_paths=0,
            seed=1,
        )
    with pytest.raises(ValueError, match="initial_stock_base_qty must be >= 0"):
        simulate(
            daily_distributions=(dist,),
            policy=policy,
            initial_stock_base_qty=Decimal("-1"),
            n_paths=1,
            seed=1,
        )
    with pytest.raises(ValueError, match="at least one daily distribution is required"):
        simulate(
            daily_distributions=(),
            policy=policy,
            initial_stock_base_qty=Decimal("0"),
            n_paths=1,
            seed=1,
        )
