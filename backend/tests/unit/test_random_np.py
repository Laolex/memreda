"""The numpy stream equals the scalar stream exactly (design 8.3, task 13; I-F12)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.random import MAX_SEED, CounterRandom
from memreda.core.random_np import uniform_array

seeds = st.integers(min_value=0, max_value=MAX_SEED)
# indices near 2**64 / GAMMA wrap the counter product; near 2**63 they test the top bit
starts = st.one_of(st.integers(0, 10_000), st.integers(2**62, 2**63))


@pytest.mark.invariant("I-F12")
@given(seed=seeds, start=starts, count=st.integers(0, 300))
def test_the_vector_stream_equals_the_scalar_stream_bit_for_bit(
    seed: int, start: int, count: int
) -> None:
    source = CounterRandom(seed)
    vector = uniform_array(source, start, count)
    assert vector.dtype.name == "float64"
    assert [float(v).hex() for v in vector] == [u.hex() for u in source.uniforms(start, count)]


@given(seed=seeds, key=st.text(max_size=8))
def test_a_spawned_stream_is_the_same_in_both_forms(seed: int, key: str) -> None:
    child = CounterRandom(seed).spawn("win", "day", key)
    assert list(uniform_array(child, 0, 50)) == child.uniforms(0, 50)


def test_the_vector_stream_stays_inside_the_open_unit_interval() -> None:
    draws = uniform_array(CounterRandom(7), 0, 200_000)
    assert float(draws.min()) > 0.0
    assert float(draws.max()) < 1.0


def test_negative_arguments_are_refused() -> None:
    with pytest.raises(ValueError, match="index"):
        uniform_array(CounterRandom(1), -1, 3)
    with pytest.raises(ValueError, match="count"):
        uniform_array(CounterRandom(1), 0, -1)
