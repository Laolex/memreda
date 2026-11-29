"""Empirical residual distributions shared by ``naive`` and ``seasonal_naive`` (design 4.4.2).

For a lag ``l`` in calendar days, ``E_l = { y(d + l) - y(d) }`` over dates where both days are
usable. A target with anchor ``a`` (``y(a)`` usable) gets the mixture
``Y = max(0, y(a) + e)`` with ``e`` uniform on ``E_l``. Pairs are calendar pairs: a gap removes
the pairs that touch it and moves no other pair (I-F7).

The residuals of a lag are counted once per series (kept in the view's ``memo``), so every model
and every stage that needs a lag shares one computation, and a distribution is built from the
distinct residual values rather than from every raw pair.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal, localcontext

from memreda.core.decimal import DECIMAL_CONTEXT
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.series import SeriesView

ZERO = Decimal(0)


class LagCache:
    """Residuals per lag for one series view. Cheap to create: the data lives in the view."""

    def __init__(self, view: SeriesView) -> None:
        self._view = view

    def counts(self, lag: int) -> tuple[tuple[Decimal, int], ...]:
        """``(residual, count)`` ascending by residual, for calendar pairs ``lag`` days apart."""
        key = ("residual_counts", lag)
        memo = self._view.memo
        found = memo.get(key)
        if found is None:
            with localcontext(DECIMAL_CONTEXT):
                tally = Counter(later - earlier for _, earlier, later in self._view.lag_pairs(lag))
            found = tuple(sorted(tally.items()))
            memo[key] = found
        return found

    def residuals(self, lag: int) -> tuple[Decimal, ...]:
        """Every residual, expanded (ascending). Kept for tests and diagnostics."""
        return tuple(e for e, c in self.counts(lag) for _ in range(c))

    def n_pairs(self, lag: int) -> int:
        return sum(c for _, c in self.counts(lag))


def anchored_distribution(view: SeriesView, cache: LagCache, anchor: date, lag: int) -> Empirical:
    """The predictive for a target ``lag`` days after a usable anchor date."""
    base = view.value_on(anchor)
    if base is None:
        raise ValueError("the anchor must be a usable date")
    values: list[Decimal] = []
    counts: list[int] = []
    clipped = 0  # residuals that would take the demand to zero or below
    with localcontext(DECIMAL_CONTEXT):
        for residual, count in cache.counts(lag):
            candidate = base + residual
            if candidate <= 0:
                clipped += count
            else:
                values.append(candidate)
                counts.append(count)
    if clipped:
        values.insert(0, ZERO)
        counts.insert(0, clipped)
    return Empirical(tuple(values), tuple(counts))
