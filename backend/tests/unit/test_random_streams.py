"""Counter-based streams, canonical hashing and run metadata."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.core.canonical import canonical_json, sha256_hex, sha256_lines
from memreda.core.random import GAMMA, MAX_SEED, CounterRandom, mix64
from memreda.core.runmeta import UNKNOWN, collect_run_metadata, platform_fingerprint

seeds = st.integers(0, MAX_SEED)


def test_mix64_matches_the_published_splitmix64_sequence_for_seed_zero() -> None:
    # Reference outputs of SplitMix64 started at state 0 (Vigna's public-domain generator).
    assert mix64(GAMMA) == 0xE220A8397B1DCDAF
    assert mix64(2 * GAMMA) == 0x6E789E6AA1B965F4
    assert mix64(3 * GAMMA) == 0x06C45D188009454F


def test_uniform_golden_values_are_pinned() -> None:
    rng = CounterRandom(0)
    assert rng.uniform(0) == pytest.approx(0xE220A8397B1DCDAF / 2**64, abs=1e-12)
    # A change of these numbers would silently change every stored forecast.
    assert [rng.uniform(i) for i in range(3)] == [
        0.8833108082136426,
        0.4315279970485101,
        0.026433771592597854,
    ]


@given(seed=seeds, index=st.integers(0, 10**9))
def test_uniforms_are_strictly_inside_the_open_interval(seed: int, index: int) -> None:
    u = CounterRandom(seed).uniform(index)
    assert 0.0 < u < 1.0


def test_the_extreme_mixer_outputs_map_strictly_inside_the_open_interval() -> None:
    # Found by this test: with 53 bits the top value rounded to exactly 1.0.
    low = ((0 >> 12) + 0.5) / float(1 << 52)
    high = ((((1 << 64) - 1) >> 12) + 0.5) / float(1 << 52)
    assert 0.0 < low < high < 1.0
    assert high == 1.0 - 2.0**-53


@given(seed=seeds, start=st.integers(0, 10**6), count=st.integers(0, 50))
def test_a_draw_does_not_depend_on_other_draws(seed: int, start: int, count: int) -> None:
    rng = CounterRandom(seed)
    batch = rng.uniforms(start, count)
    assert batch == [CounterRandom(seed).uniform(start + i) for i in range(count)]
    # reading other indices first changes nothing: the source holds no state
    rng.uniform(start + 10_000)
    assert rng.uniforms(start, count) == batch


@given(seed=seeds, h=st.integers(1, 40))
def test_a_prefix_is_unchanged_when_the_stream_is_read_further(seed: int, h: int) -> None:
    rng = CounterRandom(seed)
    assert rng.uniforms(0, h) == rng.uniforms(0, h + 25)[:h]


def test_spawn_is_stable_distinct_and_fits_bigint() -> None:
    root = CounterRandom(12345)
    a = root.spawn("store", "product", "primary")
    assert a.seed == root.spawn("store", "product", "primary").seed
    assert 0 <= a.seed <= MAX_SEED
    others = {
        root.spawn("store", "product", "baseline").seed,
        root.spawn("store", "product2", "primary").seed,
        root.spawn("store", "product").seed,
        CounterRandom(12346).spawn("store", "product", "primary").seed,
        root.spawn(1).seed,
        root.spawn("1").seed,
    }
    assert a.seed not in others
    assert len(others) == 6  # 1 and "1" differ: JSON types differ


def test_spawn_golden_value_is_pinned() -> None:
    # pinned: derived by SHA-256(seed_be8 || '["a",2]') >> 1
    assert CounterRandom(1).spawn("a", 2).seed == 989104234837268164


def test_invalid_seed_index_and_key_are_rejected() -> None:
    for bad in (-1, MAX_SEED + 1, True):
        with pytest.raises(ValueError, match="seed must be"):
            CounterRandom(bad)
    with pytest.raises(ValueError, match="index must be"):
        CounterRandom(1).uniform(-1)
    with pytest.raises(TypeError, match="str or int"):
        CounterRandom(1).spawn(1.5)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="str or int"):
        CounterRandom(1).spawn(True)


def test_uniforms_look_uniform_over_a_million_draws() -> None:
    # Tolerance: sd of a mean of N U(0,1) is 0.2887/sqrt(N) = 2.9e-4; 5 sd = 1.5e-3.
    draws = CounterRandom(2026).uniforms(0, 1_000_000)
    assert min(draws) > 0.0
    assert max(draws) < 1.0
    assert abs(sum(draws) / len(draws) - 0.5) < 1.5e-3


# ---------------------------------------------------------------- canonical hashing
def test_canonical_json_is_ordered_compact_ascii() -> None:
    assert canonical_json({"b": [1, None, "é"], "a": True}) == '{"a":true,"b":[1,null,"\\u00e9"]}'
    with pytest.raises(ValueError, match="not JSON compliant"):
        canonical_json({"x": float("nan")})
    with pytest.raises(ValueError, match="not JSON compliant"):
        canonical_json({"x": float("inf")})


def test_hash_golden_values_are_pinned() -> None:
    assert sha256_hex("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    expected = "2318bcb69c3831a2f4bf36267acf11142d66ba13ec1c545cb609948a9d6ad06e"
    assert sha256_lines([["a", 1], None]) == sha256_hex('["a",1]\nnull\n') == expected


# ---------------------------------------------------------------- run metadata
def test_unknown_metadata_is_recorded_and_flagged_not_omitted() -> None:
    meta = collect_run_metadata({}, {"python": "3.12.0"})
    assert (meta.code_version, meta.lock_sha256) == (UNKNOWN, UNKNOWN)
    assert meta.flags == ("code_version_unknown", "lock_hash_unknown")
    assert meta.as_dict()["platform"] == {"python": "3.12.0"}


def test_valid_metadata_is_kept_and_malformed_metadata_is_rejected() -> None:
    sha = "ab" * 32
    ok = collect_run_metadata({"MEMREDA_GIT_SHA": "A1B2C3D", "MEMREDA_LOCK_SHA256": sha}, {})
    assert (ok.code_version, ok.lock_sha256, ok.flags) == ("a1b2c3d", sha, ())
    bad = collect_run_metadata({"MEMREDA_GIT_SHA": "not a sha", "MEMREDA_LOCK_SHA256": "zz"}, {})
    assert bad.flags == ("code_version_unknown", "lock_hash_unknown")


def test_platform_fingerprint_names_interpreter_and_tracked_libraries() -> None:
    info = platform_fingerprint()
    assert {"python", "implementation", "machine", "system", "numpy", "scipy"} <= set(info)
