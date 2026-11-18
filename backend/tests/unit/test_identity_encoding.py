"""Unambiguous identity and hashing (I-D16, task 03A)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from memreda.ingestion.domain.validation import encode_line_id
from tests.fixtures.synthetic import hash_probe
from tests.fixtures.synthetic.builders import LINES_HEADER, lines_profile
from tests.unit.test_ingestion_validation import codes, run

BACKEND = Path(__file__).resolve().parents[2]

# Hash format version 1 of tests/fixtures/synthetic/hash_probe.py. If this changes, the
# canonical encoding changed: that invalidates every stored validation run's
# ``result_sha256``, so bump the format deliberately and document it.
GOLDEN_RESULT_SHA256 = "898fce564334b02055ae3a2e1864a943aeebdd0c1b35a16ba8ad2104ab2260f4"


def line(receipt: str, number: str, minute: int = 0) -> tuple[str, ...]:
    return (receipt, number, f"2026-03-01 10:{minute:02d}:00", "RICE-KG", "1", "", "")


@pytest.mark.invariant("I-D16")
def test_line_ids_are_json_arrays() -> None:
    assert encode_line_id(["R1", "1"]) == '["R1","1"]'
    assert encode_line_id(["a\x1fb", "c"]) == '["a\\u001fb","c"]'
    assert encode_line_id(['q"|,', "\n"]) == '["q\\"|,","\\n"]'


@pytest.mark.invariant("I-D16")
def test_parts_that_used_to_collide_on_the_old_separator_are_distinct() -> None:
    """With ``\\x1f`` as the join character these two receipts had the same id, so a
    valid file was rejected as containing duplicates."""
    assert encode_line_id(["a\x1fb", "c"]) != encode_line_id(["a", "b\x1fc"])
    _, outcomes, _ = run(
        lines_profile(),
        LINES_HEADER,
        [line("a\x1fb", "c", 0), line("a", "b\x1fc", 1)],
    )
    assert [o.accepted for o in outcomes] == [True, True]


@pytest.mark.invariant("I-D16")
@pytest.mark.parametrize(
    "first",
    [("a|b", "c"), ("a,b", "c"), ('a"b', "c"), ("[a", "b]"), ("a\\", "b"), ("a\nb", "c")],
)
def test_delimiter_characters_inside_parts_never_merge_receipts(first: tuple[str, str]) -> None:
    merged = (first[0] + first[1], "")  # what a naive concatenation would produce
    assert encode_line_id(list(first)) != encode_line_id([merged[0]])
    _, outcomes, _ = run(
        lines_profile(), LINES_HEADER, [line(*first, minute=0), line(first[0], first[1] + "2", 1)]
    )
    assert all(o.accepted for o in outcomes)


@pytest.mark.invariant("I-D15")
def test_a_true_duplicate_is_still_rejected_with_control_characters() -> None:
    _, outcomes, _ = run(
        lines_profile(), LINES_HEADER, [line("a\x1fb", "c", 0), line("a\x1fb", "c", 5)]
    )
    assert [o.accepted for o in outcomes] == [False, False]
    assert all("duplicate_identity_in_file" in codes(o) for o in outcomes)


def _probe_in_new_process(hash_seed: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMREDA_")}
    env["PYTHONHASHSEED"] = hash_seed
    env["PYTHONPATH"] = str(BACKEND)
    result = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.synthetic.hash_probe"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return result.stdout.strip()


@pytest.mark.invariant("I-D16")
def test_result_hash_is_identical_across_processes_and_hash_seeds() -> None:
    in_process = hash_probe.compute()
    assert in_process == GOLDEN_RESULT_SHA256
    assert {_probe_in_new_process(seed) for seed in ("0", "1", "424242")} == {in_process}


@pytest.mark.invariant("I-D16")
def test_hash_changes_when_a_delimiter_moves_between_fields() -> None:
    base = [("a|b", "c", "2026-03-01 10:00:00", "RICE-KG", "2", "", "")]
    moved = [("a", "b|c", "2026-03-01 10:00:00", "RICE-KG", "2", "", "")]
    first, _, _ = run(lines_profile(), LINES_HEADER, base)
    second, _, _ = run(lines_profile(), LINES_HEADER, moved)
    assert first.result_sha256 != second.result_sha256
