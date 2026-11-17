"""Meta-test (testing.md): every invariant has at least one test that names it."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INVARIANTS = ROOT / ".kiro" / "steering" / "mathematical-invariants.md"
TESTS = ROOT / "backend" / "tests"
# Families whose modules are not implemented yet (forecasting, evaluation,
# simulation, optimization). Their tests arrive with those specs.
NOT_YET_IMPLEMENTED = ("I-F", "I-E", "I-S", "I-O")
# Implemented by design but enforced outside test-addressable code paths.
DEFERRED = {
    "I-L2": "advisory: no outbound ordering integration exists to test",
    "I-L5": "replay is not implemented yet (ADR 0001)",
}


def test_every_implemented_invariant_is_named_by_a_test() -> None:
    defined = set(re.findall(r"\*\*(I-[A-Z]\d+)\b", INVARIANTS.read_text(encoding="utf-8")))
    marked = set()
    for path in TESTS.rglob("*.py"):
        marked |= set(re.findall(r'invariant\("(I-[A-Z]\d+)"\)', path.read_text(encoding="utf-8")))
    required = {i for i in defined if not i.startswith(NOT_YET_IMPLEMENTED)} - set(DEFERRED)
    assert sorted(required - marked) == []
