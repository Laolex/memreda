"""Inventory replenishment policies for simulation (design 7.2).

A policy is a named, serialisable rule: when on-hand stock at the start of a day
(after receipts) is at or below the reorder point, an order for a fixed quantity
is placed and arrives after a fixed lead time. This is the simplest policy; more
sophisticated ones (time-varying, service-level based) can be added later without
changing the engine.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class ReorderPolicy:
    """A (reorder point, order quantity) policy with fixed lead time.

    At the start of each day, after any scheduled receipts, if on-hand stock is
    at or below ``reorder_point_base_qty`` an order for
    ``order_quantity_base_qty`` is placed. It arrives ``lead_time_days`` days
    later. Order and reorder-point quantities are whole base units.
    """

    reorder_point_base_qty: Decimal
    order_quantity_base_qty: Decimal
    lead_time_days: int

    def __post_init__(self) -> None:
        if self.reorder_point_base_qty < 0:
            raise ValueError("reorder_point_base_qty must be >= 0")
        if self.order_quantity_base_qty < 0:
            raise ValueError("order_quantity_base_qty must be >= 0")
        if self.lead_time_days < 0:
            raise ValueError("lead_time_days must be >= 0")
        if not self._is_whole(self.reorder_point_base_qty):
            raise ValueError("reorder_point_base_qty must be a whole number of base units")
        if not self._is_whole(self.order_quantity_base_qty):
            raise ValueError("order_quantity_base_qty must be a whole number of base units")

    @staticmethod
    def _is_whole(value: Decimal) -> bool:
        return value == value.to_integral_value()
