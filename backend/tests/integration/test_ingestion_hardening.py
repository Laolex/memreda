"""Task 03A defects through HTTP and PostgreSQL. All data is synthetic."""

from __future__ import annotations

import os
import stat
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    LINES_HEADER,
    csv_bytes,
    daily_profile,
    lines_profile,
)
from tests.integration.ingestion_support import Api, count_rows, stored_object

CRLF = b"\r\n"
ONE_ROW = [("01/02/2026", "RICE-KG", "2", "", "")]


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    store = api.store()
    rice = api.product("RICE-KG", base_unit="kg")
    return {
        "store": store,
        "rice": rice,
        "daily": api.profile(daily_profile(), "pos-daily"),
        "lines": api.profile(lines_profile(line_id=False), "pos-lines"),
        "lines_tz": api.profile(
            lines_profile(line_id=False, datetime_format="%Y-%m-%d %H:%M:%S%z"), "pos-lines-tz"
        ),
    }


# ---------------------------------------------------------------- blank lines


def test_a_blank_line_flood_below_the_limit_is_one_issue_and_the_file_is_preserved(
    api: Api, shop: dict[str, str], app_engine: Engine, tmp_path: Path
) -> None:
    content = csv_bytes(DAILY_HEADER, ONE_ROW) + CRLF * 9_000
    batch = api.upload(shop["store"], shop["daily"], content)
    validated = api.validate(batch["id"])

    assert validated["state"] == "validated"
    run = validated["latest_validation"]
    assert (run["rows_total"], run["rows_accepted"]) == (1, 1)
    profile = run["quality_profile"]
    assert (profile["blank_lines_skipped"], profile["blank_line_runs"]) == (9_000, 1)
    # Database write volume: one issue row and one raw row, not 9,000.
    assert count_rows(app_engine, api.tenant_id, "row_issue", batch_id=batch["id"]) == 1
    assert count_rows(app_engine, api.tenant_id, "raw_row", batch_id=batch["id"]) == 1
    # Source preservation (I-D1): the blank lines are still in the stored bytes.
    assert stored_object(tmp_path, api.tenant_id, content).read_bytes() == content
    [issue] = api.issues(batch["id"])
    assert issue["code"] == "blank_line_skipped"
    assert issue["details"] == {"first_line": 4, "last_line": 9_003, "count": 9_000}
    assert api.commit(batch["id"])["observations_created"] == 1


def test_a_blank_line_flood_above_the_limit_fails_the_file(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    content = csv_bytes(DAILY_HEADER, ONE_ROW) + CRLF * 11_000
    batch = api.upload(shop["store"], shop["daily"], content)
    failed = api.validate(batch["id"])
    assert (failed["state"], failed["failure_code"]) == ("failed", "too_many_blank_lines")
    assert count_rows(app_engine, api.tenant_id, "row_issue", batch_id=batch["id"]) == 1
    assert count_rows(app_engine, api.tenant_id, "raw_row", batch_id=batch["id"]) == 0
    assert api.commit(batch["id"], expect=409)["code"] == "invalid_batch_state"


def test_alternating_blank_lines_are_itemized_up_to_a_cap_then_summarized(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    start = date(2025, 1, 1)
    content = csv_bytes(DAILY_HEADER, [])
    for day in range(300):
        stamp = (start + timedelta(days=day)).strftime("%d/%m/%Y")
        content += f"{stamp},RICE-KG,1,,\r\n\r\n".encode()
    batch = api.upload(shop["store"], shop["daily"], content)
    run = api.validate(batch["id"])["latest_validation"]
    assert (run["rows_total"], run["rows_accepted"]) == (300, 300)
    assert run["quality_profile"]["blank_lines_skipped"] == 300
    assert run["quality_profile"]["blank_line_runs"] == 300
    assert len(api.issues(batch["id"], code="blank_line_skipped")) == 100
    [summary] = api.issues(batch["id"], code="blank_lines_summarized")
    assert summary["details"] == {"runs": 200, "lines": 200}
    assert summary["line_number"] is None
    assert count_rows(app_engine, api.tenant_id, "row_issue", batch_id=batch["id"]) == 101


# ---------------------------------------------------------------- huge numbers


def test_oversized_numbers_are_rejected_rows_not_server_errors(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    rows = [
        ("01/02/2026", "RICE-KG", "9" * 39, "", ""),
        ("02/02/2026", "RICE-KG", "9" * 2_000, "", ""),
        ("03/02/2026", "RICE-KG", "1", "", "9" * 38 + ".99"),
        ("04/02/2026", "RICE-KG", "1", "", "92233720368547758.08"),
        ("05/02/2026", "RICE-KG", "1.0000001", "", ""),
        ("06/02/2026", "RICE-KG", "999999999999999999.999999", "", "92233720368547758.07"),
    ]
    batch = api.upload(shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows))
    validated = api.validate(batch["id"])  # a 500 here would fail the call
    run = validated["latest_validation"]
    assert (run["rows_total"], run["rows_accepted"], run["rows_rejected"]) == (6, 1, 5)
    errors = {i["line_number"]: i["code"] for i in api.issues(batch["id"], severity="error")}
    assert errors == {
        3: "quantity_out_of_range",
        4: "quantity_out_of_range",
        5: "quantity_out_of_range",
        6: "quantity_out_of_range",
        7: "excess_precision",
    }
    stored = {i["line_number"]: i["raw_value"] for i in api.issues(batch["id"], severity="error")}
    assert stored[4] == "9" * 2_000  # the original text is preserved exactly (I-D2)

    committed = api.commit(batch["id"], accept_partial=True)
    assert committed["observations_created"] == 1
    day = api.daily(shop["store"], [shop["rice"]], "2026-02-06", "2026-02-06")
    entry = day[(shop["rice"], "2026-02-06")]
    assert entry["quantity_base_qty"] == "999999999999999999.999999"
    assert count_rows(app_engine, api.tenant_id, "sales_observation") == 1


def test_maximum_price_times_maximum_quantity_is_accepted_with_a_warning(
    api: Api, shop: dict[str, str]
) -> None:
    row = (
        "R1",
        "1",
        "2026-02-01 10:00:00",
        "RICE-KG",
        "999999999999999999.999999",
        "92233720368547758.07",
        "92233720368547758.07",
    )
    result = api.ingest(shop["store"], shop["lines"], csv_bytes(LINES_HEADER, [row]))
    assert result["observations_created"] == 1
    batch_id = result["batch"]["id"]
    [warning] = api.issues(batch_id, severity="warning")
    assert warning["code"] == "revenue_price_mismatch"
    assert warning["details"]["revenue_minor"] == 9223372036854775807


def test_timestamps_at_the_edge_of_the_calendar_are_rejected_rows(
    api: Api, shop: dict[str, str]
) -> None:
    rows = [
        ("R1", "1", "9999-12-31 23:30:00+0000", "RICE-KG", "1", "", ""),
        ("R2", "1", "0001-01-01 00:00:00+0100", "RICE-KG", "1", "", ""),
        ("R3", "1", "2026-02-01 10:00:00+0100", "RICE-KG", "1", "", ""),
    ]
    batch = api.upload(shop["store"], shop["lines_tz"], csv_bytes(LINES_HEADER, rows))
    run = api.validate(batch["id"])["latest_validation"]
    assert (run["rows_accepted"], run["rows_rejected"]) == (1, 2)
    codes = {i["line_number"]: i["code"] for i in api.issues(batch["id"], severity="error")}
    assert codes == {3: "invalid_datetime", 4: "invalid_datetime"}


# ---------------------------------------------------------------- source integrity


@pytest.mark.invariant("I-D1")
def test_a_modified_stored_file_is_detected_before_its_data_is_used(
    api: Api, shop: dict[str, str], app_engine: Engine, tmp_path: Path
) -> None:
    content = csv_bytes(DAILY_HEADER, ONE_ROW)
    batch = api.upload(shop["store"], shop["daily"], content)
    api.validate(batch["id"])
    path = stored_object(tmp_path, api.tenant_id, content)
    assert stat.S_IMODE(path.stat().st_mode) == 0o400  # read-only does not stop its owner
    os.chmod(path, 0o600)
    path.write_bytes(content.replace(b"RICE-KG,2", b"RICE-KG,9"))

    again = api.call("POST", f"/api/v1/import-batches/{batch['id']}/validate")
    assert again.status_code == 500
    assert again.json()["code"] == "source_file_integrity_failure"
    committed = api.call(
        "POST", f"/api/v1/import-batches/{batch['id']}/commit", json={"validation_run": 1}
    )
    assert (committed.status_code, committed.json()["code"]) == (
        500,
        "source_file_integrity_failure",
    )
    assert count_rows(app_engine, api.tenant_id, "sales_observation") == 0
    state = api.get(f"/api/v1/import-batches/{batch['id']}")
    assert (state["state"], state["latest_run"]) == ("validated", 1)  # nothing moved

    path.write_bytes(content)  # restore the original bytes: the hash matches again
    assert api.commit(batch["id"])["observations_created"] == 1


# ---------------------------------------------------------------- storage permissions


def test_uploads_are_stored_in_private_directories_with_owner_read_only_files(
    api: Api, shop: dict[str, str], tmp_path: Path
) -> None:
    previous = os.umask(0)  # the result must not depend on the process umask
    try:
        content = csv_bytes(DAILY_HEADER, ONE_ROW)
        api.upload(shop["store"], shop["daily"], content)
    finally:
        os.umask(previous)
    root = tmp_path / "objects"
    stored = stored_object(tmp_path, api.tenant_id, content)
    modes = {
        "root": stat.S_IMODE(root.stat().st_mode),
        "staging": stat.S_IMODE((root / ".staging").stat().st_mode),
        "tenant": stat.S_IMODE(stored.parent.stat().st_mode),
        "object": stat.S_IMODE(stored.stat().st_mode),
    }
    assert modes == {"root": 0o700, "staging": 0o700, "tenant": 0o700, "object": 0o400}
    assert list((root / ".staging").iterdir()) == []  # the upload's temp file is gone
    assert not any(p.name.startswith(".tmp-") for p in root.rglob("*"))
