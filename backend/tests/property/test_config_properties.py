"""Property tests for configuration validation."""

from __future__ import annotations

import os

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from memreda.core.config import Settings


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("MEMREDA_"):
            monkeypatch.delenv(key)


valid_ports = st.integers(min_value=1, max_value=65535)
identifiers = st.from_regex(r"\A[a-z_][a-z0-9_]{0,20}\Z", fullmatch=True)


@given(port=valid_ports, pool=st.integers(1, 100), name=identifiers)
def test_production_never_accepts_dev_auth(port: int, pool: int, name: str) -> None:
    with pytest.raises(ValidationError):
        Settings(env="prod", dev_auth_enabled=True, db_port=port, db_pool_size=pool, db_name=name)


@given(port=st.one_of(st.integers(max_value=0), st.integers(min_value=65536)))
def test_out_of_range_ports_are_rejected(port: int) -> None:
    with pytest.raises(ValidationError):
        Settings(db_port=port)


@given(port=valid_ports, name=identifiers)
def test_valid_settings_round_trip_into_database_url(port: int, name: str) -> None:
    url = Settings(db_port=port, db_name=name).database_url()
    assert url.port == port
    assert url.database == name


@given(name=st.text(min_size=1, max_size=30).filter(lambda s: not s.isascii() or "'" in s))
def test_unsafe_database_names_are_rejected(name: str) -> None:
    with pytest.raises(ValidationError):
        Settings(db_name=name)
