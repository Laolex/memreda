"""Pure simulation domain types and engine.

No I/O, no clock, no framework imports. All randomness flows through an injected
``RandomSource`` so every run is reproducible (I-S3).
"""

from __future__ import annotations

from memreda.simulation.domain.engine import simulate
from memreda.simulation.domain.policy import ReorderPolicy
from memreda.simulation.domain.results import PathResult, SimulationResult

__all__ = [
    "PathResult",
    "ReorderPolicy",
    "SimulationResult",
    "simulate",
]
