from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests never read the developer's MEMREDA_* environment or .env values."""
    for key in list(os.environ):
        if key.startswith("MEMREDA_"):
            monkeypatch.delenv(key)
