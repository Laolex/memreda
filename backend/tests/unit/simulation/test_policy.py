"""Unit tests for the replenishment policy domain type."""

from __future__ import annotations

from decimal import Decimal

import pytest

from memreda.simulation.domain.policy import ReorderPolicy


def test_valid_policy() -> None:
    p = ReorderPolicy(
        reorder_point_base_qty=Decimal("10"),
        order_quantity_base_qty=Decimal("50"),
        lead_time_days=2,
    )
    assert p.reorder_point_base_qty == Decimal("10")
    assert p.order_quantity_base_qty == Decimal("50")
    assert p.lead_time_days == 2


@pytest.mark.parametrize(
    ("rop", "oq", "lt", "code"),
    [
        (Decimal("-1"), Decimal("10"), 2, "reorder_point_base_qty must be >= 0"),
        (Decimal("10"), Decimal("-1"), 2, "order_quantity_base_qty must be >= 0"),
        (Decimal("10"), Decimal("10"), -1, "lead_time_days must be >= 0"),
        (Decimal("10.5"), Decimal("10"), 2, "reorder_point_base_qty must be a whole number"),
        (Decimal("10"), Decimal("10.5"), 2, "order_quantity_base_qty must be a whole number"),
    ],
)
def test_invalid_policy_is_rejected(rop: Decimal, oq: Decimal, lt: int, code: str) -> None:
    with pytest.raises(ValueError, match=code):
        ReorderPolicy(
            reorder_point_base_qty=rop,
            order_quantity_base_qty=oq,
            lead_time_days=lt,
        )
