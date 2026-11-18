"""Configured ingestion limits are enforced, and the documented defaults stay in step."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from memreda.core.config import Settings
from memreda.ingestion.domain.csv_reader import Limits
from tests.fixtures.synthetic.builders import DAILY_HEADER, csv_bytes, daily_profile, daily_rows
from tests.integration.ingestion_support import Api


@pytest.fixture
def settings_overrides() -> dict[str, Any]:
    return {"ingest_max_rows": 3, "ingest_max_blank_lines": 2, "ingest_max_file_bytes": 600}


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    api.product("RICE-KG", base_unit="kg", aliases=("RICE",))
    return {"store": api.store(), "profile": api.profile(daily_profile())}


def failed_code(api: Api, shop: dict[str, str], content: bytes) -> str:
    batch = api.upload(shop["store"], shop["profile"], content)
    result = api.validate(batch["id"])
    assert result["state"] == "failed"
    return str(result["failure_code"])


def test_the_row_limit_is_configurable_and_exact(api: Api, shop: dict[str, str]) -> None:
    start = date(2026, 2, 1)
    at_limit = csv_bytes(DAILY_HEADER, daily_rows(["RICE-KG"], start, 3))
    over = csv_bytes(DAILY_HEADER, daily_rows(["RICE-KG"], start, 4))
    ok = api.upload(shop["store"], shop["profile"], at_limit)
    assert api.validate(ok["id"])["state"] == "validated"
    assert failed_code(api, shop, over) == "too_many_rows"


def test_the_blank_line_limit_is_configurable(api: Api, shop: dict[str, str]) -> None:
    row = [("01/02/2026", "RICE-KG", "1", "", "")]
    assert failed_code(api, shop, csv_bytes(DAILY_HEADER, row) + b"\r\n" * 3) == (
        "too_many_blank_lines"
    )


def test_the_file_size_limit_is_configurable(api: Api, shop: dict[str, str]) -> None:
    too_big = csv_bytes(DAILY_HEADER, [("01/02/2026", "RICE-KG", "1", "", "x" * 700)])
    response = api.call(
        "POST",
        "/api/v1/import-batches",
        params={"store_id": shop["store"], "profile_id": shop["profile"]},
        content=too_big,
        headers={"Content-Type": "text/csv"},
    )
    assert (response.status_code, response.json()["code"]) == (413, "file_too_large")


def test_documented_defaults_agree_between_settings_and_domain_limits() -> None:
    settings, limits = Settings(env="test"), Limits()
    assert settings.ingest_max_rows == limits.max_rows == 10_000
    assert settings.ingest_max_file_bytes == limits.max_file_bytes == 10 * 1024 * 1024
    assert settings.ingest_max_cell_chars == limits.max_cell_chars == 4_096
    assert settings.ingest_max_columns == limits.max_columns == 200
    assert settings.ingest_max_blank_lines == limits.max_blank_lines == 10_000
