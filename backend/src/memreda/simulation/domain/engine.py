"""Core simulation engine: pure, deterministic, seeded (I-S1 to I-S4).

Samples demand paths from forecast distributions via inverse transform and
simulates the stock balance under a replenishment policy. Reads no clock, does
no I/O, imports only ``memreda.core`` and ``memreda.forecasting.domain``.

The engine is intentionally small: one replenishment policy, one lead time, no
shelf life (waste is always 0), no backorders. More complexity (supplier
calendars, per-product lead-time distributions, shelf life) belongs in later
tasks once this core is proven.
"""

from __future__ import annotations

import math
from decimal import Decimal
from fractions import Fraction

from memreda.core.random import CounterRandom, RandomSource
from memreda.forecasting.domain.families import AnyDistribution

from .policy import ReorderPolicy
from .results import PathResult, SimulationResult


def _sample_demand(
    distribution: AnyDistribution,
    rng: RandomSource,
    index: int,
) -> int:
    """Draw one integer demand value via inverse transform sampling.

    ``u = rng.uniform(index)`` is uniform on (0, 1); applying the distribution's
    quantile function (inverse CDF) yields a value distributed as the
    distribution. The draw for a given ``(path, day)`` index is independent of
    every other draw and of processing order (counter-based stream, I-S3).
    """
    u = rng.uniform(index)
    level = Fraction(str(u)).limit_denominator(10**12)
    qty = distribution.quantile(level)
    if qty < 0:
        raise ValueError(f"distribution quantile is negative: {qty}")
    if not qty == qty.to_integral_value():
        raise ValueError(f"distribution quantile is not a whole base unit: {qty}")
    return int(qty)


def _se_proportion(count: int, n: int) -> Fraction:
    """MC standard error of a proportion ``count / n``."""
    if n < 2:
        return Fraction(0)
    p = Fraction(count, n)
    var = p * (1 - p) / n
    return Fraction(math.sqrt(float(var))).limit_denominator(10**12)


def _se_mean(values: list[float]) -> Fraction:
    """MC standard error of the mean of ``values``."""
    n = len(values)
    if n < 2:
        return Fraction(0)
    mean = sum(values) / n
    variance = sum((x - mean) ** 2 for x in values) / (n - 1)
    se = math.sqrt(variance / n)
    return Fraction(se).limit_denominator(10**12)


def _path_result(
    *,
    daily_distributions: tuple[AnyDistribution, ...],
    policy: ReorderPolicy,
    initial_stock: Decimal,
    path_rng: RandomSource,
) -> PathResult:
    """Simulate one path over the horizon and return its per-path result.

    Stock balance (I-S1): ``on_hand_end = on_hand_start + received - fulfilled - wasted``
    with ``wasted = 0`` (no shelf life yet) and
    ``fulfilled = min(demand, on_hand_start + received)`` (I-S2).
    ``on_hand_end >= 0`` always (no backorders).
    """
    horizon = len(daily_distributions)
    on_hand = initial_stock
    total_demand = Decimal(0)
    total_fulfilled = Decimal(0)
    total_holding = Decimal(0)
    stockout_days = 0
    total_waste = Decimal(0)

    # Pending receipts: day index -> quantity arriving on that day.
    receipts: dict[int, Decimal] = {}

    for day in range(horizon):
        # 1. Receive any orders arriving today.
        received = receipts.pop(day, Decimal(0))
        available = on_hand + received

        # 2. Reorder decision: order when on-hand (after receipts) <= reorder point.
        if available <= policy.reorder_point_base_qty:
            arrival_day = day + policy.lead_time_days
            if arrival_day < horizon:
                receipts[arrival_day] = (
                    receipts.get(arrival_day, Decimal(0)) + policy.order_quantity_base_qty
                )

        # 3. Demand arrives: one draw per (path, day), independent.
        demand = Decimal(_sample_demand(daily_distributions[day], path_rng, day))

        # 4. Fulfil: served from available stock only (I-S2 bounds).
        fulfilled = min(demand, available)
        on_hand = available - fulfilled

        total_demand += demand
        total_fulfilled += fulfilled
        total_holding += on_hand  # holding cost on end-of-day stock

        if fulfilled < demand:
            stockout_days += 1

    fill_rate = (
        Fraction(0)
        if total_demand == 0
        else Fraction(int(total_fulfilled * 10**6), int(total_demand * 10**6))
    )

    return PathResult(
        stockout_days=stockout_days,
        unfulfilled_base_qty=total_demand - total_fulfilled,
        fill_rate=fill_rate,
        ending_stock_base_qty=on_hand,
        total_holding_cost_minor=int(total_holding),
        total_waste_base_qty=total_waste,
    )


def simulate(
    *,
    daily_distributions: tuple[AnyDistribution, ...],
    policy: ReorderPolicy,
    initial_stock_base_qty: Decimal,
    n_paths: int,
    seed: int,
) -> SimulationResult:
    """Run ``n_paths`` Monte Carlo simulation paths and aggregate results.

    Each path draws demand independently from the daily distributions using a
    counter-based random stream (I-S3): the same ``seed`` always produces the
    same paths and the same aggregate result.

    Returns aggregate statistics with Monte Carlo standard errors (I-S4).
    """
    if n_paths < 1:
        raise ValueError("n_paths must be >= 1")
    if initial_stock_base_qty < 0:
        raise ValueError("initial_stock_base_qty must be >= 0")
    if not daily_distributions:
        raise ValueError("at least one daily distribution is required")

    horizon = len(daily_distributions)
    root = CounterRandom(seed)

    path_results: list[PathResult] = []
    for p in range(n_paths):
        path_rng = root.spawn("sim", "path", p)
        path_results.append(
            _path_result(
                daily_distributions=daily_distributions,
                policy=policy,
                initial_stock=initial_stock_base_qty,
                path_rng=path_rng,
            )
        )

    # ---- Aggregate with MC standard errors (I-S4) ----
    n_stockout_paths = sum(1 for r in path_results if r.stockout_days > 0)
    stockout_probability = Fraction(n_stockout_paths, n_paths)
    stockout_se = _se_proportion(n_stockout_paths, n_paths)

    fill_rates = [float(r.fill_rate) for r in path_results]
    mean_fill_rate = sum(fill_rates) / n_paths
    fill_se = _se_mean(fill_rates)
    mean_fill_rate_frac = Fraction(mean_fill_rate).limit_denominator(10**12)

    ending_stocks = [float(r.ending_stock_base_qty) for r in path_results]
    ending_se = _se_mean(ending_stocks)
    exact_ending = sum((r.ending_stock_base_qty for r in path_results), Decimal(0)) / n_paths

    holding_costs = [float(r.total_holding_cost_minor) for r in path_results]
    mean_holding = sum(holding_costs) / n_paths
    holding_se = _se_mean(holding_costs)

    return SimulationResult(
        paths=n_paths,
        seed=seed,
        horizon_days=horizon,
        stockout_probability=stockout_probability,
        stockout_probability_se=stockout_se,
        expected_fill_rate=mean_fill_rate_frac,
        fill_rate_se=fill_se,
        expected_ending_stock_base_qty=exact_ending,
        ending_stock_se=ending_se,
        expected_holding_cost_minor=Decimal(mean_holding).quantize(Decimal("1")),
        holding_cost_se=holding_se,
        expected_waste_base_qty=Decimal(0),
        waste_se=Fraction(0),
    )
