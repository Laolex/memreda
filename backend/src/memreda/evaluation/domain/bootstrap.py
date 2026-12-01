"""Seeded block bootstrap of a model-versus-baseline loss comparison (design 6.4).

Forecasts from neighbouring origins overlap (an origin 7 days later shares most target days),
so origins are not independent. The resampling therefore keeps the dependence in the data:

1. series are resampled with replacement (a series is the unit of independence);
2. inside a drawn series, *blocks of consecutive origins* are resampled with replacement,
   with block length ``ceil(horizon / spacing)``.

Randomness is counter-based: resample ``r`` reads its own stream ``("boot", r)``, so a result
does not depend on the order of any other work, and the same seed gives the same interval.
Within a resample the draws are consumed in a fixed order (a series, then its blocks, then the
next series), at consecutive stream indices. They are generated in one block per resample, which
is identical to drawing them one at a time and several times faster.
Arithmetic is plain IEEE-754 in a fixed order, so results repeat across runs on one platform.
These intervals describe sampling variation of a *backtest*; they say nothing about the
knowledge-time optimism of class A evidence (ADR 0008).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from memreda.core.random import RandomSource

DEFAULT_RESAMPLES = 2000
LOWER_TAIL = 0.025
UPPER_TAIL = 0.975


@dataclass(frozen=True, slots=True)
class SeriesLossPath:
    """Per-origin losses of the model and the baseline for one series, in origin order.

    Domain: each loss is 0 or a sum of mean pinball losses of 6-decimal quantities, so it is
    at least about 1e-9 and far below 1e15. Quotients of such sums cannot underflow or
    overflow float64; subnormal inputs are outside the domain (found by Hypothesis).
    """

    model: tuple[float, ...]
    baseline: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.model) != len(self.baseline) or not self.model:
            raise ValueError("a loss path needs the same, nonzero number of origins for both")

    @classmethod
    def of(cls, model: Sequence[float], baseline: Sequence[float]) -> SeriesLossPath:
        return cls(tuple(model), tuple(baseline))

    @property
    def n_origins(self) -> int:
        return len(self.model)


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    skill: tuple[float, float] | None
    geometric_ratio: tuple[float, float] | None
    n_resamples: int
    n_undefined_skill: int
    n_undefined_ratio: int
    block_length: int


def block_length(horizon: int, spacing: int) -> int:
    return max(1, math.ceil(horizon / spacing))


def _scale_to_index(u: float, bound: int) -> int:
    """A uniform integer in ``[0, bound)`` from a draw ``u`` in the open interval (0, 1)."""
    index = int(u * bound)
    return index if index < bound else bound - 1


def draw_origin_indices(
    n_origins: int, block: int, stream: RandomSource, cursor: int
) -> tuple[list[int], int]:
    """Resample ``n_origins`` positions as consecutive blocks (moving-block bootstrap).

    The reference implementation, one draw at a time. Blocks have length ``min(block,
    n_origins)`` and start anywhere a whole block fits. Enough blocks are drawn to reach
    ``n_origins`` positions and the last is truncated, so a resampled series always has exactly
    as many origins as the original. Returns the positions and the next unused stream index.
    """
    size = min(block, n_origins)
    indices: list[int] = []
    while len(indices) < n_origins:
        start = _scale_to_index(stream.uniform(cursor), n_origins - size + 1)
        cursor += 1
        indices.extend(range(start, start + min(size, n_origins - len(indices))))
    return indices, cursor


def _origin_indices(
    draws: Sequence[float], cursor: int, n_origins: int, block: int
) -> tuple[list[int], int]:
    """The same as ``draw_origin_indices`` but reading pre-generated draws."""
    size = min(block, n_origins)
    bound = n_origins - size + 1
    indices: list[int] = []
    while len(indices) < n_origins:
        start = _scale_to_index(draws[cursor], bound)
        cursor += 1
        indices.extend(range(start, start + min(size, n_origins - len(indices))))
    return indices, cursor


def draws_per_resample(paths: Sequence[SeriesLossPath], block: int) -> int:
    """An upper bound on the draws one resample can consume (one series pick + its blocks)."""
    most_blocks = max(math.ceil(p.n_origins / min(block, p.n_origins)) for p in paths)
    return len(paths) * (1 + most_blocks)


def percentile_interval(values: list[float]) -> tuple[float, float] | None:
    """Type-1 percentile interval at 2.5% and 97.5%. ``None`` for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    m = len(ordered)
    low = max(0, math.ceil(LOWER_TAIL * m) - 1)
    high = min(m - 1, math.ceil(UPPER_TAIL * m) - 1)
    return ordered[low], ordered[high]


def bootstrap_comparison(
    paths: Sequence[SeriesLossPath],
    *,
    horizon: int,
    spacing: int,
    rng: RandomSource,
    n_resamples: int = DEFAULT_RESAMPLES,
) -> BootstrapResult:
    """Intervals for skill ``1 - sum(model) / sum(baseline)`` and the geometric loss ratio.

    The geometric ratio is ``exp(mean over series of log(model_s / baseline_s))`` over drawn
    series whose two loss totals are both positive.
    """
    if not paths:
        raise ValueError("a bootstrap needs at least one series")
    block = block_length(horizon, spacing)
    n_series = len(paths)
    budget = draws_per_resample(paths, block)
    skills: list[float] = []
    ratios: list[float] = []
    for r in range(n_resamples):
        draws = rng.spawn("boot", r).uniforms(0, budget)
        cursor = 0
        total_model = total_base = 0.0
        logs: list[float] = []
        for _ in range(n_series):
            path = paths[_scale_to_index(draws[cursor], n_series)]
            cursor += 1
            indices, cursor = _origin_indices(draws, cursor, path.n_origins, block)
            series_model = sum(path.model[k] for k in indices)
            series_base = sum(path.baseline[k] for k in indices)
            total_model += series_model
            total_base += series_base
            if series_model > 0 and series_base > 0:
                logs.append(math.log(series_model / series_base))
        if total_base > 0:
            skills.append(1.0 - total_model / total_base)
        if logs:
            ratios.append(math.exp(math.fsum(logs) / len(logs)))
    return BootstrapResult(
        skill=percentile_interval(skills),
        geometric_ratio=percentile_interval(ratios),
        n_resamples=n_resamples,
        n_undefined_skill=n_resamples - len(skills),
        n_undefined_ratio=n_resamples - len(ratios),
        block_length=block,
    )
