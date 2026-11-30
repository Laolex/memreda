"""Vectorised form of the counter-based stream (design 8.3, ADR 0007).

``uniform_array(source, start, count)[i]`` equals ``source.uniform(start + i)`` bit for bit.
numpy ``uint64`` arrays wrap modulo 2**64 like the masked Python integers of
``memreda.core.random``, and ``x >> 12`` is below 2**52, so its conversion to float64 and the
division by 2**52 are exact. No numpy random generator is used (NEP 19 guarantees bit
generators, not ``Generator`` methods).

Kept apart from ``memreda.core.random`` so the scalar stream stays standard-library only.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from memreda.core.random import _MIX_1, _MIX_2, GAMMA, RandomSource

_TWO52 = float(1 << 52)


def uniform_array(source: RandomSource, start: int, count: int) -> NDArray[np.float64]:
    """Draws ``start .. start + count - 1`` of ``source`` as a float64 array."""
    if start < 0:
        raise ValueError("stream index must be >= 0")
    if count < 0:
        raise ValueError("count must be >= 0")
    j = np.arange(start + 1, start + count + 1, dtype=np.uint64)
    x = np.uint64(source.seed) + j * np.uint64(GAMMA)
    x ^= x >> np.uint64(30)
    x *= np.uint64(_MIX_1)
    x ^= x >> np.uint64(27)
    x *= np.uint64(_MIX_2)
    x ^= x >> np.uint64(31)
    return ((x >> np.uint64(12)).astype(np.float64) + 0.5) / _TWO52
