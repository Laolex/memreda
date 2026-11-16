"""Pure recommendation decision rules and ledger hash-chain rules."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from memreda.ledger.domain.chain import (
    GENESIS_HASH,
    ChainedEntry,
    canonical_json,
    first_invalid_sequence,
    next_entry,
)
from memreda.recommendation.domain.approval import (
    DecisionAction,
    RecommendationExpired,
    RecommendationNotPending,
    RecommendationState,
    StaleRecommendationVersion,
    decide,
)
from tests.factories import T0


def _decide(**overrides: object) -> RecommendationState:
    args: dict[str, object] = {
        "state": RecommendationState.PROPOSED,
        "version": 3,
        "expires_at": T0 + timedelta(days=1),
        "action": DecisionAction.APPROVE,
        "expected_version": 3,
        "now": T0,
    }
    args.update(overrides)
    return decide(**args)  # type: ignore[arg-type]


def test_pending_recommendation_can_be_approved_or_rejected() -> None:
    assert _decide() is RecommendationState.APPROVED
    assert _decide(action=DecisionAction.REJECT) is RecommendationState.REJECTED
    assert _decide(expires_at=None) is RecommendationState.APPROVED


@pytest.mark.parametrize("state", [s for s in RecommendationState if s.value != "proposed"])
def test_only_pending_recommendations_are_decidable(state: RecommendationState) -> None:
    with pytest.raises(RecommendationNotPending):
        _decide(state=state)


def test_expiry_is_inclusive() -> None:
    with pytest.raises(RecommendationExpired):
        _decide(expires_at=T0)


def test_version_must_match_what_was_reviewed() -> None:
    with pytest.raises(StaleRecommendationVersion) as info:
        _decide(expected_version=2)
    assert info.value.extensions == {"expected_version": 2, "current_version": 3}


# ---------------------------------------------------------------- ledger chain


def _chain(n: int) -> list[ChainedEntry]:
    tenant, prev = uuid4(), None
    entries: list[ChainedEntry] = []
    for i in range(n):
        prev = next_entry(
            previous=prev,
            tenant_id=tenant,
            payload_type="test.event.v1",
            subject_id=uuid4(),
            payload={"n": i, "note": "synthetic ₦"},
            recorded_at=T0 + timedelta(seconds=i),
        )
        entries.append(prev)
    return entries


@pytest.mark.invariant("I-L4")
def test_chain_starts_at_genesis_and_links() -> None:
    entries = _chain(3)
    assert [e.sequence for e in entries] == [1, 2, 3]
    assert entries[0].prev_hash == GENESIS_HASH
    assert entries[1].prev_hash == entries[0].entry_hash
    assert first_invalid_sequence(entries) is None


@pytest.mark.invariant("I-L4")
@pytest.mark.parametrize(
    "change",
    [
        {"payload": canonical_json({"n": 99, "note": "synthetic ₦"})},
        {"payload_type": "test.other.v1"},
        {"subject_id": uuid4()},
        {"recorded_at": T0 + timedelta(days=9)},
        {"tenant_id": uuid4()},
        {"entry_hash": "f" * 64},
    ],
)
def test_any_modification_is_detected(change: dict[str, object]) -> None:
    entries = _chain(3)
    entries[1] = replace(entries[1], **change)  # type: ignore[arg-type]
    assert first_invalid_sequence(entries) == 2


@pytest.mark.invariant("I-L4")
def test_deleting_or_reordering_entries_is_detected() -> None:
    entries = _chain(3)
    assert first_invalid_sequence([entries[0], entries[2]]) == 3
    assert first_invalid_sequence([entries[1], entries[0]]) == 2


def test_canonical_json_rejects_floats_and_sorts_keys() -> None:
    assert canonical_json({"b": 1, "a": [True, None]}) == '{"a":[true,null],"b":1}'
    with pytest.raises(TypeError, match="floats"):
        canonical_json({"amount": 1.5})
    with pytest.raises(TypeError, match="floats"):
        canonical_json({"nested": [{"x": float("nan")}]})


def test_payload_is_stored_as_canonical_text() -> None:
    entry = _chain(1)[0]
    assert entry.payload == canonical_json(json.loads(entry.payload))
