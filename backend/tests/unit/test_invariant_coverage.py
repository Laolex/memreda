"""Meta-test (testing.md): every invariant has at least one test that names it."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INVARIANTS = ROOT / ".kiro" / "steering" / "mathematical-invariants.md"
TESTS = ROOT / "backend" / "tests"
# Families whose modules are not implemented yet. Their tests arrive with those specs.
NOT_YET_IMPLEMENTED = ("I-S", "I-O")

# Implemented by design but enforced outside test-addressable code paths, or belonging to a
# part of a spec that has no code yet. Each entry names where its test will come from.
DEFERRED = {
    "I-L2": "advisory: no outbound ordering integration exists to test",
    "I-L5": "replay is not implemented yet (ADR 0001)",
    "I-F6": "forecast persistence: oracle-forecasting task 18",
    "I-F10": "cumulative windows: oracle-forecasting task 16",
    "I-F15": "the value_kind database constraint: oracle-forecasting task 18",
    "I-F17": "cumulative windows: oracle-forecasting task 16",
    "I-F19": "cumulative windows: oracle-forecasting task 16",
    "I-E8": "proper-scoring test of the metrics: oracle-forecasting task 11",
}


def test_every_implemented_invariant_is_named_by_a_test() -> None:
    defined = set(re.findall(r"\*\*(I-[A-Z]\d+)\b", INVARIANTS.read_text(encoding="utf-8")))
    marked = set()
    for path in TESTS.rglob("*.py"):
        marked |= set(re.findall(r'invariant\("(I-[A-Z]\d+)"\)', path.read_text(encoding="utf-8")))
    required = {i for i in defined if not i.startswith(NOT_YET_IMPLEMENTED)} - set(DEFERRED)
    assert sorted(required - marked) == []


def test_deferred_invariants_still_exist_and_are_not_already_tested() -> None:
    """A deferral that is out of date (the invariant was removed, or now has a test) must go."""
    defined = set(re.findall(r"\*\*(I-[A-Z]\d+)\b", INVARIANTS.read_text(encoding="utf-8")))
    marked = set()
    for path in TESTS.rglob("*.py"):
        if path.name == Path(__file__).name:
            continue
        marked |= set(re.findall(r'invariant\("(I-[A-Z]\d+)"\)', path.read_text(encoding="utf-8")))
    assert set(DEFERRED) <= defined
    assert sorted(set(DEFERRED) & marked) == []
