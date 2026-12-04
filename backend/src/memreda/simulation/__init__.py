"""Simulation module: inventory simulation runs and outcome distributions.

Public surface: ``simulation.api`` (use cases), ``simulation.domain`` (pure types
and engine), ``simulation.persistence`` (SQL adapters). The domain engine is
pure: no clock, no I/O, no framework imports. Seeded counter-based randomness
makes every run reproducible (I-S3).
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
