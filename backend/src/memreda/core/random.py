"""Counter-based, stateless random streams (ADR 0007, design 8.3).

A stream is a pure function of ``(seed, index)``. A draw never depends on how many other
draws were made, on processing order, or on how long a horizon is, so a series' result does
not change when other series are added or removed (I-F12) and a window of ``k`` days is
the prefix of a window of ``H`` days.

``u(j) = (((mix64(seed + (j + 1) * GAMMA)) >> 12) + 0.5) / 2**52``: uniform on the open
interval (0, 1), never exactly 0 or 1. ``mix64`` is the SplitMix64 finalizer. Only 52 bits
are used on purpose: ``k + 0.5`` is exact in float64 for ``k < 2**52`` and the division is
by a power of two, so the extremes ``2**-53`` and ``1 - 2**-53`` are exact. With 53 bits the
top value would round to exactly 1.0.

``spawn(*key)`` derives an independent stream: the first 63 bits of
``SHA-256(seed_be8 || canonical_json(key))``. Seeds therefore fit PostgreSQL ``bigint``.
This module is pure: no clock, no global state, no third-party imports.
"""

from __future__ import annotations

import hashlib
from typing import Protocol

from memreda.core.canonical import canonical_json

MASK64 = (1 << 64) - 1
GAMMA = 0x9E3779B97F4A7C15
MAX_SEED = (1 << 63) - 1
_TWO52 = float(1 << 52)
_MIX_1 = 0xBF58476D1CE4E5B9
_MIX_2 = 0x94D049BB133111EB

KeyPart = str | int


def mix64(value: int) -> int:
    """The SplitMix64 output finalizer on a 64-bit integer."""
    x = value & MASK64
    x ^= x >> 30
    x = (x * _MIX_1) & MASK64
    x ^= x >> 27
    x = (x * _MIX_2) & MASK64
    x ^= x >> 31
    return x


class RandomSource(Protocol):
    @property
    def seed(self) -> int: ...

    def uniform(self, index: int) -> float:
        """The draw at ``index`` (>= 0), strictly inside (0, 1)."""
        ...

    def uniforms(self, start: int, count: int) -> list[float]: ...

    def spawn(self, *key: KeyPart) -> RandomSource: ...


class CounterRandom:
    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not 0 <= seed <= MAX_SEED:
            raise ValueError(f"seed must be an integer in [0, 2**63 - 1], got {seed!r}")
        self._seed = seed

    @property
    def seed(self) -> int:
        return self._seed

    def uniform(self, index: int) -> float:
        if index < 0:
            raise ValueError("stream index must be >= 0")
        x = mix64(self._seed + (index + 1) * GAMMA)
        return ((x >> 12) + 0.5) / _TWO52

    def uniforms(self, start: int, count: int) -> list[float]:
        """``uniform(start) .. uniform(start + count - 1)``, identical to the single-draw method.

        The mixer is inlined: a bootstrap needs hundreds of thousands of draws, and a call per
        draw dominated its run time.
        """
        if start < 0:
            raise ValueError("stream index must be >= 0")
        if count < 0:
            raise ValueError("count must be >= 0")
        seed = self._seed
        out: list[float] = []
        append = out.append
        for j in range(start + 1, start + count + 1):
            x = (seed + j * GAMMA) & MASK64
            x ^= x >> 30
            x = (x * _MIX_1) & MASK64
            x ^= x >> 27
            x = (x * _MIX_2) & MASK64
            x ^= x >> 31
            append(((x >> 12) + 0.5) / _TWO52)
        return out

    def spawn(self, *key: KeyPart) -> CounterRandom:
        for part in key:
            if isinstance(part, bool) or not isinstance(part, str | int):
                raise TypeError("stream key parts must be str or int")
        digest = hashlib.sha256(self._seed.to_bytes(8, "big") + canonical_json(list(key)).encode())
        return CounterRandom(int.from_bytes(digest.digest()[:8], "big") >> 1)
