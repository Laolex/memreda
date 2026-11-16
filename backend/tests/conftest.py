"""Shared test configuration.

Hypothesis profiles (select with HYPOTHESIS_PROFILE):
  ci  (default) derandomized, so every run explores the same examples.
  dev           randomized and broader, for local exploration.
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, settings

settings.register_profile("ci", derandomize=True, max_examples=100, deadline=None)
settings.register_profile(
    "dev", max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
