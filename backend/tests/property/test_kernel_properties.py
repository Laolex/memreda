"""Property tests: strict decimals and the ledger hash chain (I-L4)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.decimal import decimal_places, parse_strict_decimal
from memreda.ledger.domain.chain import ChainedEntry, first_invalid_sequence, next_entry
from tests.factories import T0

finite_decimals = st.decimals(allow_nan=False, allow_infinity=False, places=6)


@given(value=finite_decimals)
def test_plain_decimal_text_round_trips_exactly(value: Decimal) -> None:
    text = f"{value:f}"
    parsed = parse_strict_decimal(text)
    assert parsed == value
    assert decimal_places(parsed) == decimal_places(Decimal(text))


@given(text=st.text(max_size=12))
def test_parser_accepts_only_plain_ascii_decimals(text: str) -> None:
    try:
        parse_strict_decimal(text)
    except ValueError:
        return
    assert all(c in "+-.0123456789" for c in text)


json_scalars = st.none() | st.booleans() | st.integers() | st.text(max_size=20)
payloads = st.dictionaries(
    st.text(max_size=8),
    st.recursive(
        json_scalars,
        lambda inner: (
            st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner, max_size=3)
        ),
        max_leaves=8,
    ),
    max_size=5,
)


def _build(tenant: UUID, items: list[tuple[UUID, dict[str, object]]]) -> list[ChainedEntry]:
    chain: list[ChainedEntry] = []
    for i, (subject, payload) in enumerate(items):
        chain.append(
            next_entry(
                previous=chain[-1] if chain else None,
                tenant_id=tenant,
                payload_type="synthetic.event.v1",
                subject_id=subject,
                payload=payload,
                recorded_at=T0 + timedelta(microseconds=i),
            )
        )
    return chain


@pytest.mark.invariant("I-L4")
@given(
    tenant=st.uuids(),
    items=st.lists(st.tuples(st.uuids(), payloads), min_size=1, max_size=6),
    data=st.data(),
)
def test_chain_verifies_and_detects_any_payload_change(
    tenant: UUID, items: list[tuple[UUID, dict[str, object]]], data: st.DataObject
) -> None:
    chain = _build(tenant, items)
    assert first_invalid_sequence(chain) is None
    index = data.draw(st.integers(0, len(chain) - 1))
    original = json.loads(chain[index].payload)
    changed = {**original, "__tampered__": True}
    tampered = list(chain)
    tampered[index] = replace(
        chain[index],
        payload=json.dumps(changed, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
    )
    assert first_invalid_sequence(tampered) == index + 1
