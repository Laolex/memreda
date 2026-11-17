"""Ingestion end to end over HTTP and PostgreSQL. All data is synthetic."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from memreda.ingestion.persistence.repository import SqlIngestionRepository
from tests.factories import T0
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    INVENTORY_HEADER,
    LINES_HEADER,
    csv_bytes,
    daily_profile,
    daily_rows,
    inventory_profile,
    lines_profile,
)
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api

FEB = date(2026, 2, 1)


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    """A synthetic store with two products, a carton conversion and one POS alias."""
    store = api.store()
    milk = api.product("MILK-400G", aliases=("M400",))
    rice = api.product("RICE-KG", base_unit="kg")
    api.conversion(milk, "carton", "24")
    return {
        "store": store,
        "milk": milk,
        "rice": rice,
        "daily": api.profile(daily_profile(), "pos-daily"),
        "lines": api.profile(lines_profile(), "pos-lines"),
        "lines_noid": api.profile(lines_profile(line_id=False), "pos-lines-noid"),
        "inventory": api.profile(inventory_profile(), "stock-count"),
    }


def _count(engine: Engine, api: Api, table: str, batch_id: str | None = None) -> int:
    sql = f"SELECT count(*) FROM ingestion.{table}"
    params: dict[str, Any] = {}
    if batch_id:
        sql += " WHERE batch_id = :b"
        params["b"] = batch_id
    with engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        return int(conn.execute(text(sql), params).scalar_one())


# ---------------------------------------------------------------- happy path and semantics


@pytest.mark.invariant("I-D5")
def test_daily_import_distinguishes_observed_zero_and_missing(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    rows = [
        ("01/02/2026", "MILK-400G", "2", "carton", "₦9,600.00"),
        ("02/02/2026", "M400", "0", "", "0"),
        ("01/02/2026", "RICE-KG", "1.5", "", ""),
    ]
    result = api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, rows),
        coverage=("2026-02-01", "2026-02-03"),
    )
    assert result["observations_created"] == 3
    assert result["coverage_dates_without_rows"] == ["2026-02-03"]

    days = api.daily(shop["store"], [shop["milk"], shop["rice"]], "2026-02-01", "2026-02-04")
    milk, rice = shop["milk"], shop["rice"]
    assert (
        days[(milk, "2026-02-01")]["status"],
        days[(milk, "2026-02-01")]["quantity_base_qty"],
    ) == ("observed", "48")
    assert days[(milk, "2026-02-01")]["value_kind"] == "observed"
    assert days[(milk, "2026-02-02")]["status"] == "observed"  # explicit zero row
    assert days[(milk, "2026-02-02")]["quantity_base_qty"] == "0"
    assert days[(rice, "2026-02-02")]["status"] == "observed_zero"  # covered, no row
    assert days[(rice, "2026-02-03")]["quantity_base_qty"] == "0"
    assert (
        days[(rice, "2026-02-04")]["status"],
        days[(rice, "2026-02-04")]["quantity_base_qty"],
    ) == ("missing", None)  # outside coverage: unknown, not zero
    assert days[(milk, "2026-02-01")]["censoring"] == "no_inventory_evidence"


def test_without_coverage_absent_days_are_missing(api: Api, shop: dict[str, str]) -> None:
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")]),
    )
    days = api.daily(shop["store"], [shop["rice"]], "2026-02-01", "2026-02-01")
    assert days[(shop["rice"], "2026-02-01")]["status"] == "missing"


@pytest.mark.invariant("I-D1")
@pytest.mark.invariant("I-D3")
def test_source_bytes_are_preserved_and_every_observation_traces_back(
    api: Api, shop: dict[str, str], tmp_path: Path, app_engine: Engine
) -> None:
    content = csv_bytes(DAILY_HEADER, [("01/02/2026", " M400 ", "3", "", "₦300.00")])
    result = api.ingest(shop["store"], shop["daily"], content)
    batch = result["batch"]
    stored = tmp_path / "objects" / str(api.tenant_id) / hashlib.sha256(content).hexdigest()
    assert stored.read_bytes() == content
    assert hashlib.sha256(stored.read_bytes()).hexdigest() == hashlib.sha256(content).hexdigest()

    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, api.tenant_id)
        obs_id = conn.execute(
            text("SELECT id FROM ingestion.sales_observation WHERE batch_id = :b"),
            {"b": batch["id"]},
        ).scalar_one()
    trace = api.get(f"/api/v1/observations/{obs_id}/trace")
    assert trace["raw_row"]["cells"] == ["01/02/2026", " M400 ", "3", "", "₦300.00"]
    assert trace["raw_row"]["line_number"] == 3  # banner line 1, header line 2
    assert trace["source_file_sha256"] == hashlib.sha256(content).hexdigest()
    assert trace["observation"]["value_kind"] == "observed"
    assert trace["observation"]["revenue_minor"] == 30_000
    assert trace["profile"]["version"] == 1


# ---------------------------------------------------------------- idempotency


@pytest.mark.invariant("I-D7")
def test_reimporting_the_same_bytes_is_refused_and_creates_nothing(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    content = csv_bytes(DAILY_HEADER, daily_rows(["MILK-400G"], FEB, 3))
    first = api.ingest(shop["store"], shop["daily"], content)
    retry = api.upload(
        shop["store"], shop["daily"], content, expect=409, filename="renamed_synthetic.csv"
    )
    assert retry["code"] == "duplicate_import"
    assert retry["existing_batch_id"] == first["batch"]["id"]
    assert _count(app_engine, api, "sales_observation") == 3
    assert _count(app_engine, api, "source_file") == 1

    other_store = api.store("ABUJA-01")
    second = api.upload(other_store, shop["daily"], content)
    assert second["source_file_id"] == first["batch"]["source_file_id"]  # bytes stored once


def test_upload_retry_before_validation_returns_the_existing_batch(
    api: Api, shop: dict[str, str]
) -> None:
    content = csv_bytes(DAILY_HEADER, daily_rows(["MILK-400G"], FEB, 1))
    batch = api.upload(shop["store"], shop["daily"], content)
    retry = api.upload(shop["store"], shop["daily"], content, expect=409)
    assert (retry["existing_batch_id"], retry["existing_state"]) == (batch["id"], "uploaded")


def test_retraction_allows_reimport_and_hides_data_from_later_knowledge_times(
    api: Api, shop: dict[str, str]
) -> None:
    content = csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "4", "", "")])
    milk = shop["milk"]
    before_commit = api.clock.now().isoformat()
    committed = api.ingest(shop["store"], shop["daily"], content)
    known_at_commit = committed["batch"]["committed_at"]

    assert (
        api.post(
            f"/api/v1/import-batches/{committed['batch']['id']}/retract",
            {"reason": "  "},
            expect=422,
        )["code"]
        == "reason_required"
    )
    retracted = api.post(
        f"/api/v1/import-batches/{committed['batch']['id']}/retract",
        {"reason": "Synthetic: wrong store"},
        expect=200,
    )
    assert retracted["state"] == "retracted"

    def status(as_of: str | None) -> str:
        return str(
            api.daily(shop["store"], [milk], "2026-02-01", "2026-02-01", as_of)[
                (milk, "2026-02-01")
            ]["status"]
        )

    assert status(before_commit) == "missing"
    assert status(known_at_commit) == "observed"  # history is not rewritten (I-D11)
    assert status(None) == "missing"
    again = api.ingest(shop["store"], shop["daily"], content)
    assert again["observations_created"] == 1
    assert status(None) == "observed"
    assert status(known_at_commit) == "observed"


@pytest.mark.invariant("I-D11")
def test_as_of_answers_are_stable_after_later_imports(api: Api, shop: dict[str, str]) -> None:
    milk = shop["milk"]
    first = api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")]),
    )
    k = first["batch"]["committed_at"]
    snapshot = api.daily(shop["store"], [milk], "2026-02-01", "2026-02-02", k)
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("02/02/2026", "MILK-400G", "5", "", "")]),
    )
    assert api.daily(shop["store"], [milk], "2026-02-01", "2026-02-02", k) == snapshot
    future = (T0 + timedelta(days=1)).isoformat()
    assert (
        api.get(
            "/api/v1/daily-sales",
            expect=422,
            params={
                "store_id": shop["store"],
                "product_id": [milk],
                "from": "2026-02-01",
                "to": "2026-02-01",
                "as_of": future,
            },
        )["code"]
        == "as_of_in_future"
    )


# ---------------------------------------------------------------- validation failures


def test_header_problems_fail_the_batch(api: Api, shop: dict[str, str]) -> None:
    for header, code in [
        (("Date", "Item", "Qty", "Unit", "Amount"), "required_column_missing"),
        (("Date", "Item Code", "Qty", "Qty", "Unit", "Amount"), "duplicate_header"),
    ]:
        batch = api.upload(
            shop["store"],
            shop["daily"],
            csv_bytes(header, [("01/02/2026",) + ("1",) * (len(header) - 1)]),
        )
        failed = api.validate(batch["id"])
        assert (failed["state"], failed["failure_code"]) == ("failed", code)
        [issue] = api.issues(batch["id"])
        assert issue["code"] == code
        assert api.validate(batch["id"], expect=409)["code"] == "invalid_batch_state"


def test_encoding_errors_report_a_byte_offset(api: Api, shop: dict[str, str]) -> None:
    content = csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")])
    batch = api.upload(shop["store"], shop["daily"], content.replace(b"MILK", b"M\xffLK"))
    failed = api.validate(batch["id"])
    assert failed["failure_code"] == "encoding_error"
    assert api.issues(batch["id"])[0]["details"]["byte_offset"] > 0


def test_upload_limits_and_media_types(api: Api, shop: dict[str, str]) -> None:
    resp = api.call(
        "POST",
        "/api/v1/import-batches",
        params={"store_id": shop["store"], "profile_id": shop["daily"]},
        content=b"a,b\n",
        headers={"Content-Type": "application/pdf"},
        expect=415,
    )
    assert resp.json()["code"] == "unsupported_media_type"
    assert api.upload(shop["store"], shop["daily"], b"", expect=422)["code"] == "empty_file"
    assert (
        api.upload(shop["store"], "00000000-0000-0000-0000-000000000000", b"x", expect=404)["code"]
        == "mapping_profile_not_found"
    )


@pytest.mark.invariant("I-D5")
def test_partial_commit_and_rejected_dates_block_coverage(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    rows = [
        ("01/02/2026", "MILK-400G", "2", "", ""),
        ("02/02/2026", "MILK-400G", "two", "", ""),  # invalid number
        ("03/02/2026", "UNKNOWN-SKU", "1", "", ""),  # unknown product
        ("31/02/2026", "RICE-KG", "1", "", ""),  # impossible date
        ("04/02/2026", "RICE-KG", "1", "", ""),
    ]
    batch = api.upload(shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows))
    validated = api.validate(batch["id"])
    run = validated["latest_validation"]
    assert (run["rows_total"], run["rows_accepted"], run["rows_rejected"]) == (5, 2, 3)
    profile = run["quality_profile"]
    assert profile["dates_with_rejected_rows"] == ["2026-02-02", "2026-02-03"]
    assert profile["rejected_rows_without_date"] == 1
    errors = api.issues(batch["id"], severity="error")
    assert {(i["line_number"], i["code"]) for i in errors} == {
        (4, "invalid_number"),
        (5, "unknown_product"),
        (6, "invalid_date"),
    }
    assert {i["raw_value"] for i in errors} == {"two", "UNKNOWN-SKU", "31/02/2026"}

    assert api.commit(batch["id"], expect=409)["code"] == "partial_not_accepted"
    blocked = api.commit(
        batch["id"], accept_partial=True, coverage=("2026-02-01", "2026-02-01"), expect=422
    )
    assert blocked["code"] == "coverage_blocked_by_rejections"  # an undated rejected row
    assert _count(app_engine, api, "sales_observation") == 0
    committed = api.commit(batch["id"], accept_partial=True)
    assert committed["observations_created"] == 2
    assert api.commit(batch["id"], expect=409)["code"] == "invalid_batch_state"


@pytest.mark.invariant("I-D13")
def test_coverage_on_dates_with_rejected_rows_is_refused(api: Api, shop: dict[str, str]) -> None:
    rows = [("01/02/2026", "MILK-400G", "2", "", ""), ("02/02/2026", "UNKNOWN-SKU", "1", "", "")]
    batch = api.upload(shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows))
    api.validate(batch["id"])
    refused = api.commit(
        batch["id"], accept_partial=True, coverage=("2026-02-01", "2026-02-02"), expect=422
    )
    assert (refused["code"], refused["blocked_dates"]) == (
        "coverage_blocked_by_rejections",
        ["2026-02-02"],
    )
    ok = api.commit(batch["id"], accept_partial=True, coverage=("2026-02-01", "2026-02-01"))
    assert ok["coverage_record_id"] is not None
    days = api.daily(shop["store"], [shop["rice"]], "2026-02-01", "2026-02-02")
    assert days[(shop["rice"], "2026-02-01")]["status"] == "observed_zero"
    assert days[(shop["rice"], "2026-02-02")]["status"] == "missing"  # not complete: unknown


@pytest.mark.invariant("I-D15")
def test_duplicate_rows_in_a_file_are_all_rejected(api: Api, shop: dict[str, str]) -> None:
    rows = [("01/02/2026", "MILK-400G", "2", "", ""), ("01/02/2026", "M400", "3", "", "")]
    batch = api.upload(shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows))
    run = api.validate(batch["id"])["latest_validation"]
    assert run["rows_rejected"] == 2
    assert run["quality_profile"]["duplicate_key_groups"] == 1
    assert api.commit(batch["id"], accept_partial=True, expect=409)["code"] == "nothing_to_commit"


def test_revalidation_after_adding_an_alias_resolves_unknown_products(
    api: Api, shop: dict[str, str]
) -> None:
    batch = api.upload(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "RICE-POS-9", "2", "", "")]),
    )
    assert api.validate(batch["id"])["latest_validation"]["rows_rejected"] == 1
    api.post(
        f"/api/v1/products/{shop['rice']}/aliases",
        {"source_system": "synthetic-pos", "kind": "code", "value": "rice-pos-9"},
    )
    second = api.validate(batch["id"])
    assert (second["latest_run"], second["latest_validation"]["rows_accepted"]) == (2, 1)
    assert api.commit(batch["id"], run=1, expect=409)["code"] == "stale_validation_run"
    assert api.commit(batch["id"], run=2)["observations_created"] == 1


# ---------------------------------------------------------------- double counting


@pytest.mark.parametrize("daily_first", [True, False])
@pytest.mark.invariant("I-D12")
def test_daily_totals_and_receipt_lines_never_double_count(
    api: Api, shop: dict[str, str], daily_first: bool
) -> None:
    daily = csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "5", "", "")])
    lines = csv_bytes(
        LINES_HEADER,
        [
            ("R1", "1", "2026-02-01 10:00:00", "MILK-400G", "2", "100", "200"),
            ("R1", "2", "2026-02-01 10:00:00", "RICE-KG", "1", "50", "50"),
        ],
    )
    first, second = ((daily, shop["daily"]), (lines, shop["lines"]))
    if not daily_first:
        first, second = second, first
    api.ingest(shop["store"], first[1], first[0])
    batch = api.upload(shop["store"], second[1], second[0])
    run = api.validate(batch["id"])["latest_validation"]
    assert run["quality_profile"]["issues_by_code"]["granularity_conflict"] == 1
    if run["rows_accepted"]:
        api.commit(batch["id"], accept_partial=True)
    else:
        assert api.commit(batch["id"], accept_partial=True, expect=409)["code"] == (
            "nothing_to_commit"
        )
    milk = api.daily(shop["store"], [shop["milk"]], "2026-02-01", "2026-02-01")
    expected = "5" if daily_first else "2"
    assert milk[(shop["milk"], "2026-02-01")]["quantity_base_qty"] == expected


def test_lines_without_ids_cannot_overlap_committed_lines(api: Api, shop: dict[str, str]) -> None:
    row = ("R1", "1", "2026-02-01 10:00:00", "MILK-400G", "1", "100", "100")
    api.ingest(shop["store"], shop["lines_noid"], csv_bytes(LINES_HEADER, [row]))
    batch = api.upload(
        shop["store"],
        shop["lines_noid"],
        csv_bytes(
            LINES_HEADER, [row, ("R2", "1", "2026-02-02 10:00:00", "MILK-400G", "1", "100", "100")]
        ),
    )
    run = api.validate(batch["id"])["latest_validation"]
    assert run["quality_profile"]["issues_by_code"]["overlapping_unidentified_lines"] == 1
    assert run["rows_accepted"] == 1  # the other date is fine


def test_receipt_lines_are_summed_as_derived_daily_values(api: Api, shop: dict[str, str]) -> None:
    lines = csv_bytes(
        LINES_HEADER,
        [
            ("R1", "1", "2026-02-01 10:00:00", "MILK-400G", "2", "100", "200"),
            ("R2", "1", "2026-02-01 18:00:00", "MILK-400G", "3", "100", "300"),
            ("R3", "1", "2026-02-01 23:30:00", "MILK-400G", "1", "100", "100"),
        ],
    )
    api.ingest(shop["store"], shop["lines"], lines)
    entry = api.daily(shop["store"], [shop["milk"]], "2026-02-01", "2026-02-01")[
        (shop["milk"], "2026-02-01")
    ]
    assert (entry["quantity_base_qty"], entry["value_kind"], entry["observation_count"]) == (
        "6",
        "derived",
        3,
    )


@pytest.mark.invariant("I-D13")
def test_coverage_cannot_claim_dates_that_other_batches_report(
    api: Api, shop: dict[str, str]
) -> None:
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "RICE-KG", "1", "", "")]),
    )
    batch = api.upload(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")]),
    )
    api.validate(batch["id"])
    refused = api.commit(batch["id"], coverage=("2026-02-01", "2026-02-01"), expect=422)
    assert refused["code"] == "coverage_overlaps_other_data"


def test_rows_on_dates_covered_by_another_batch_are_rejected(
    api: Api, shop: dict[str, str]
) -> None:
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "RICE-KG", "1", "", "")]),
        coverage=("2026-02-01", "2026-02-01"),
    )
    batch = api.upload(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")]),
    )
    run = api.validate(batch["id"])["latest_validation"]
    assert run["quality_profile"]["issues_by_code"]["date_covered_by_other_batch"] == 1


# ---------------------------------------------------------------- inventory and stockouts


@pytest.mark.invariant("I-D14")
def test_stockout_evidence_is_reported_without_inferring_demand(
    api: Api, shop: dict[str, str]
) -> None:
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(
            DAILY_HEADER,
            [("01/02/2026", "MILK-400G", "4", "", ""), ("02/02/2026", "MILK-400G", "1", "", "")],
        ),
    )
    api.ingest(
        shop["store"],
        shop["inventory"],
        csv_bytes(
            INVENTORY_HEADER, [("2026-02-01", "MILK-400G", "0"), ("2026-02-02", "MILK-400G", "7")]
        ),
    )
    days = api.daily(shop["store"], [shop["milk"]], "2026-02-01", "2026-02-03")
    milk = shop["milk"]
    d1, d2, d3 = (days[(milk, f"2026-02-0{i}")] for i in (1, 2, 3))
    assert (d1["censoring"], d1["zero_on_hand_snapshots"], d1["quantity_base_qty"]) == (
        "possibly_censored",
        1,
        "4",
    )  # sales stay sales; no demand estimate
    assert d2["censoring"] == "no_stockout_observed"
    assert (d3["status"], d3["censoring"]) == ("missing", "no_inventory_evidence")


def test_inventory_coverage_claims_are_refused(api: Api, shop: dict[str, str]) -> None:
    batch = api.upload(
        shop["store"],
        shop["inventory"],
        csv_bytes(INVENTORY_HEADER, [("2026-02-01", "MILK-400G", "3")]),
    )
    api.validate(batch["id"])
    assert (
        api.commit(batch["id"], coverage=("2026-02-01", "2026-02-01"), expect=422)["code"]
        == "coverage_on_inventory"
    )


# ---------------------------------------------------------------- rollback


def test_failure_mid_commit_rolls_back_every_inserted_observation(
    api: Api, shop: dict[str, str], app_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 5,000 synthetic daily rows, so the commit inserts in three chunks.
    content = csv_bytes(DAILY_HEADER, daily_rows(["MILK-400G"], FEB - timedelta(days=5_000), 5_000))
    batch = api.upload(shop["store"], shop["daily"], content)
    api.validate(batch["id"])
    original = SqlIngestionRepository.add_sales
    calls = {"n": 0}

    def flaky(self: SqlIngestionRepository, *args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated failure after the first chunk was inserted")
        original(self, *args, **kwargs)

    monkeypatch.setattr(SqlIngestionRepository, "add_sales", flaky)
    response = api.call(
        "POST", f"/api/v1/import-batches/{batch['id']}/commit", json={"validation_run": 1}
    )
    assert response.status_code == 500, response.text
    assert calls["n"] == 2
    assert _count(app_engine, api, "sales_observation") == 0
    assert api.get(f"/api/v1/import-batches/{batch['id']}")["state"] == "validated"

    monkeypatch.setattr(SqlIngestionRepository, "add_sales", original)
    assert api.commit(batch["id"])["observations_created"] == 5_000


def test_conflicting_commit_after_validation_rolls_back(
    api: Api, shop: dict[str, str], app_engine: Engine
) -> None:
    content = csv_bytes(
        DAILY_HEADER,
        [("01/02/2026", "MILK-400G", "2", "", ""), ("02/02/2026", "MILK-400G", "2", "", "")],
    )
    first = api.upload(shop["store"], shop["daily"], content)
    api.validate(first["id"])
    competing = api.upload(
        shop["store"],
        shop["lines"],
        csv_bytes(
            LINES_HEADER, [("R1", "1", "2026-02-02 10:00:00", "MILK-400G", "1", "100", "100")]
        ),
    )
    api.validate(competing["id"])
    api.commit(competing["id"])
    # The reviewed validation no longer holds: commit recomputes, finds the new
    # conflict, and rolls back the observations it had already inserted.
    refused = api.commit(first["id"], expect=409)
    assert refused["code"] == "conflicts_with_committed"
    assert _count(app_engine, api, "sales_observation", first["id"]) == 0
