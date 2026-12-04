"""Simulation result types (design 7.2; I-S1 to I-S4).

Every aggregate metric carries a Monte Carlo standard error so callers can judge
simulation precision (I-S4). Point estimates use exact types (Fraction for rates
and probabilities, Decimal for quantities); SEs are approximations stored as
Fraction with a bounded denominator for JSON serialisation.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction


@dataclass(frozen=True, slots=True)
class PathResult:
    """Outcome of one simulated path over the horizon.

    Quantities are in base units; holding cost is in minor currency units (kobo)
    at one kobo per unit per day unless a different rate is configured by the
    caller.
    """

    stockout_days: int  # days where fulfilled < demand
    unfulfilled_base_qty: Decimal  # sum of (demand - fulfilled) over the horizon
    fill_rate: Fraction  # total_fulfilled / total_demand; 0 when total_demand == 0
    ending_stock_base_qty: Decimal  # on_hand at end of the last simulated day
    total_holding_cost_minor: int  # sum of end-of-day on_hand (kobo at 1/unit/day)
    total_waste_base_qty: Decimal  # units wasted; 0 unless shelf life is modelled


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Aggregate results across all Monte Carlo paths.

    ``paths`` paths are simulated; each reports its own stockout days, fill rate,
    ending stock and holding cost. Aggregate statistics are means across paths
    with Monte Carlo standard errors (I-S4).
    """

    paths: int
    seed: int
    horizon_days: int

    stockout_probability: Fraction  # paths with >= 1 stockout day / paths
    stockout_probability_se: Fraction  # MC standard error of the proportion
    expected_fill_rate: Fraction  # mean of per-path fill rates
    fill_rate_se: Fraction  # MC standard error of the mean
    expected_ending_stock_base_qty: Decimal
    ending_stock_se: Fraction  # MC standard error of the mean
    expected_holding_cost_minor: Decimal
    holding_cost_se: Fraction  # MC standard error of the mean
    expected_waste_base_qty: Decimal
    waste_se: Fraction  # MC standard error of the mean (0 unless waste modelled)
