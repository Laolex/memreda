"""SYNTHETIC evaluation fixtures: scored targets from known generating processes.

Everything here is generated from fixed seeds with the project's own counter-based stream; no
value describes a real retailer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from fractions import Fraction

from memreda.core.random import CounterRandom
from memreda.evaluation.domain.metrics import ScoredTarget
from memreda.evaluation.domain.strata import Stratum

START = date(2026, 1, 5)

# A symmetric distribution on 2..8 around 5 (probabilities in twelfths).
SYMMETRIC_PMF: tuple[tuple[int, Fraction], ...] = (
    (2, Fraction(1, 12)),
    (3, Fraction(1, 12)),
    (4, Fraction(2, 12)),
    (5, Fraction(4, 12)),
    (6, Fraction(2, 12)),
    (7, Fraction(1, 12)),
    (8, Fraction(1, 12)),
)
# Quantiles of a forecaster centred on 5, mirror-symmetric: q[i] + q[8 - i] == 10.
CENTRED = (2, 3, 4, 4, 5, 6, 6, 7, 8)


def sample(pmf: Sequence[tuple[int, Fraction]], u: float) -> int:
    """Inverse-transform draw from a discrete pmf."""
    cumulative = Fraction(0)
    for value, p in pmf:
        cumulative += p
        if u <= cumulative:
            return value
    return pmf[-1][0]


def targets_for(
    model_id: str,
    quantiles: Sequence[int],
    actuals: dict[tuple[int, int], int],
    *,
    series: int,
    origins: int,
    horizon: int,
    spacing: int,
) -> list[ScoredTarget]:
    """One static forecast per target, scored against shared actuals (overlapping folds)."""
    out: list[ScoredTarget] = []
    q = tuple(Fraction(v) for v in quantiles)
    for s in range(series):
        for k in range(origins):
            origin = START + timedelta(days=spacing * k)
            for h in range(1, horizon + 1):
                day = spacing * k + h
                out.append(
                    ScoredTarget(
                        model_id, f"synthetic-{s}", origin, origin + timedelta(days=h), h,
                        Stratum.UNCENSORED_UNVERIFIED, "smooth", Fraction(actuals[(s, day)]),
                        q, q[4],
                    )
                )  # fmt: skip
    return out


def symmetric_actuals(seed: int, *, series: int, days: int) -> dict[tuple[int, int], int]:
    """Daily actuals per series drawn independently from ``SYMMETRIC_PMF``."""
    rng = CounterRandom(seed)
    out: dict[tuple[int, int], int] = {}
    for s in range(series):
        draws = rng.spawn("series", s).uniforms(0, days + 1)
        for d in range(days + 1):
            out[(s, d)] = sample(SYMMETRIC_PMF, draws[d])
    return out
