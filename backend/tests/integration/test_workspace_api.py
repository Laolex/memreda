"""Workspace read endpoints over HTTP and PostgreSQL. All data is synthetic."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from memreda.application.ingestion import StagedUpload
from memreda.core.clock import FixedClock
from memreda.core.errors import DomainError
from memreda.core.identity import Actor, ActorKind, Role
from memreda.core.tenancy import DataOrigin
from memreda.core.tenants import create_tenant
from memreda.ingestion.api import ORIGIN_SEED
from tests.factories import T0
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    INVENTORY_HEADER,
    csv_bytes,
    daily_profile,
    inventory_profile,
)
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    store = api.store()
    milk = api.product("MILK-400G", aliases=("M400",))
    rice = api.product("RICE-KG", base_unit="kg")
    soap = api.product("SOAP-BAR")
    api.conversion(milk, "carton", "24")
    return {
        "store": store,
        "milk": milk,
        "rice": rice,
        "soap": soap,
        "daily": api.profile(daily_profile(), "pos-daily"),
        "stock": api.profile(inventory_profile(), "stock-count"),
    }


def quality(api: Api, store: str, **params: Any) -> dict[str, Any]:
    page = api.get("/api/v1/data-quality", params={"store_id": store, **params})
    assert isinstance(page, dict)
    return page


def by_sku(page: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["sku"]: p for p in page["products"]}


# ---------------------------------------------------------------- tenant context


@pytest.mark.invariant("I-D19")
def test_me_reports_who_and_whether_data_is_live_or_demonstration(
    api: Api, client: TestClient, clock: FixedClock, app_engine: Engine
) -> None:
    me = api.get("/api/v1/me")
    assert (me["data_origin"], me["tenant_name"]) == ("live", "Synthetic tenant")
    assert (me["subject"], me["kind"], me["roles"]) == (
        "analyst@synthetic.test",
        "human",
        ["analyst"],
    )
    assert me["ingestion_limits"]["max_rows"] == 10_000

    demo_id = create_tenant(
        app_engine, "Synthetic demo", FixedClock(T0), data_origin=DataOrigin.DEMONSTRATION
    )
    demo = Api(client, clock, demo_id).get("/api/v1/me")
    assert demo["data_origin"] == "demonstration"
    assert demo["tenant_id"] == str(demo_id)


def test_an_unprovisioned_tenant_gets_a_clear_conflict_not_a_server_error(
    client: TestClient, clock: FixedClock
) -> None:
    ghost = Api(client, clock, uuid4())
    problem = ghost.get("/api/v1/me", expect=409)
    assert problem["code"] == "tenant_not_provisioned"


# ---------------------------------------------------------------- demonstration isolation


@pytest.mark.invariant("I-D19")
def test_seeded_batches_cannot_exist_in_a_live_tenant(
    api: Api, shop: dict[str, str], client: TestClient, tenant_id: UUID, tmp_path: Path
) -> None:
    """The database refuses origin='seed' outside a demonstration tenant."""
    service = client.app.state.ingestion  # type: ignore[attr-defined]
    actor = Actor("seeder", tenant_id, ActorKind.SERVICE, frozenset({Role.ANALYST}), "seed")
    body = csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")])
    path = tmp_path / "seed.csv"
    path.write_bytes(body)
    staged = StagedUpload(path, hashlib.sha256(body).hexdigest(), len(body), "text/csv", "x.csv")
    with pytest.raises(DomainError) as info:
        service.upload(actor, UUID(shop["store"]), UUID(shop["daily"]), staged, origin=ORIGIN_SEED)
    assert info.value.code == "transaction_failed"
    assert api.get(f"/api/v1/import-batches?store_id={shop['store']}")["items"] == []


def test_tenant_origin_cannot_be_changed_by_the_application(
    api: Api, app_engine: Engine, tenant_id: UUID
) -> None:
    with app_engine.connect() as conn:
        set_tenant(conn, tenant_id)
        with pytest.raises(Exception, match="permission denied"):
            conn.execute(text("UPDATE core.tenant SET data_origin = 'demonstration'"))


def test_uploaded_batches_are_labelled_upload(api: Api, shop: dict[str, str]) -> None:
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")]),
    )
    [item] = api.get(f"/api/v1/import-batches?store_id={shop['store']}")["items"]
    assert item["origin"] == "upload"


# ---------------------------------------------------------------- data quality


@pytest.mark.invariant("I-D18")
def test_quality_separates_observed_zero_and_missing_days(api: Api, shop: dict[str, str]) -> None:
    rows = [
        ("01/02/2026", "MILK-400G", "2", "", ""),  # observed
        ("02/02/2026", "MILK-400G", "0", "", "0"),  # explicit zero row: observed, qty 0
        ("01/02/2026", "RICE-KG", "3", "", ""),
    ]
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, rows),
        coverage=("2026-02-01", "2026-02-03"),
    )
    # A second, uncovered stretch with only one row, so later days are unknown.
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("06/02/2026", "MILK-400G", "1", "", "")]),
    )
    page = quality(api, shop["store"], **{"from": "2026-02-01", "to": "2026-02-06"})
    milk, rice, soap = (by_sku(page)[s] for s in ("MILK-400G", "RICE-KG", "SOAP-BAR"))

    assert (page["window_from"], page["window_to"]) == ("2026-02-01", "2026-02-06")
    # milk: rows on 1, 2, 6 -> 3 observed; 3 covered with no row -> 1 zero; 4, 5 -> missing
    assert (milk["observed_days"], milk["observed_zero_days"], milk["missing_days"]) == (3, 1, 2)
    # rice: row on 1; 2, 3 covered -> zeros; 4, 5, 6 uncovered -> missing
    assert (rice["observed_days"], rice["observed_zero_days"], rice["missing_days"]) == (1, 2, 3)
    # soap never appears: covered days are true zeros, the rest unknown
    assert (soap["observed_days"], soap["observed_zero_days"], soap["missing_days"]) == (0, 3, 3)
    for p in (milk, rice, soap):
        assert p["observed_days"] + p["observed_zero_days"] + p["missing_days"] == 6
    totals = page["totals"]
    assert totals["product_days"] == 18
    assert totals["observed_days"] + totals["observed_zero_days"] + totals["missing_days"] == 18
    assert totals["missing_days"] == 8
    assert page["coverage_records"][0]["start_date"] == "2026-02-01"
    assert {x["code"] for x in page["limitations"]} >= {"missing_days", "no_inventory_evidence"}


def test_quality_without_data_says_so_instead_of_showing_zeros(
    api: Api, shop: dict[str, str]
) -> None:
    page = quality(api, shop["store"])
    assert page["window_from"] is None
    assert page["totals"] == dict.fromkeys(page["totals"], 0)
    assert [x["code"] for x in page["limitations"]] == ["no_observations"]
    assert all(p["product_days"] == 0 for p in page["products"])


def test_quality_reports_possibly_censored_sales_without_estimating_demand(
    api: Api, shop: dict[str, str]
) -> None:
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(
            DAILY_HEADER,
            [("01/02/2026", "MILK-400G", "4", "", ""), ("02/02/2026", "MILK-400G", "5", "", "")],
        ),
    )
    api.ingest(
        shop["store"],
        shop["stock"],
        csv_bytes(
            INVENTORY_HEADER,
            [
                ("2026-02-01", "MILK-400G", "0"),  # stockout on a day with sales
                ("2026-02-03", "MILK-400G", "0"),
            ],
        ),
    )  # stockout on a day with no sales row
    page = quality(api, shop["store"], **{"from": "2026-02-01", "to": "2026-02-03"})
    assert page["totals"]["possibly_censored_days"] == 2
    assert page["totals"]["censored_observed_days"] == 1
    assert page["censored_days_total"] == 2
    days = {
        (c["business_date"], c["status"], c["quantity_base_qty"]) for c in page["censored_days"]
    }
    assert days == {("2026-02-01", "observed", "4"), ("2026-02-03", "missing", None)}
    codes = {x["code"] for x in page["limitations"]}
    assert "possibly_censored" in codes
    text_ = " ".join(x["message"] for x in page["limitations"] if x["code"] == "possibly_censored")
    assert "not demand" in text_


@pytest.mark.invariant("I-D11")
def test_quality_can_be_inspected_as_of_an_earlier_knowledge_time(
    api: Api, shop: dict[str, str]
) -> None:
    first = api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "4", "", "")]),
    )
    k1 = first["batch"]["committed_at"]
    api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("02/02/2026", "MILK-400G", "7", "", "")]),
    )
    now_view = quality(api, shop["store"], **{"from": "2026-02-01", "to": "2026-02-02"})
    then_view = quality(
        api, shop["store"], **{"from": "2026-02-01", "to": "2026-02-02", "as_of": k1}
    )
    assert by_sku(now_view)["MILK-400G"]["observed_days"] == 2
    assert by_sku(then_view)["MILK-400G"]["observed_days"] == 1
    assert by_sku(then_view)["MILK-400G"]["missing_days"] == 1
    assert then_view["as_of"] == k1
    assert [b["rows_accepted"] for b in then_view["batches"]] == [1]
    assert len(now_view["batches"]) == 2
    # Asking again later with the same as_of gives the same answer.
    assert (
        quality(api, shop["store"], **{"from": "2026-02-01", "to": "2026-02-02", "as_of": k1})
        == then_view
    )


def test_quality_batches_show_rejected_and_duplicate_counts(api: Api, shop: dict[str, str]) -> None:
    rows = [
        ("01/02/2026", "MILK-400G", "2", "", ""),
        ("02/02/2026", "UNKNOWN", "1", "", ""),  # rejected
        ("03/02/2026", "MILK-400G", "1", "", ""),
        ("03/02/2026", "M400", "2", "", ""),
    ]  # duplicate group: both rejected
    api.ingest(shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows), accept_partial=True)
    page = quality(api, shop["store"])
    [batch] = page["batches"]
    assert (batch["rows_total"], batch["rows_accepted"], batch["rows_rejected"]) == (4, 1, 3)
    assert batch["duplicate_key_groups"] == 1
    assert batch["issues_by_code"]["unknown_product"] == 1
    assert batch["issues_by_code"]["duplicate_identity_in_file"] == 2
    assert batch["origin"] == "upload"


def test_quality_validates_its_parameters_and_isolates_tenants(
    api: Api, shop: dict[str, str], client: TestClient, clock: FixedClock, app_engine: Engine
) -> None:
    p = {"store_id": shop["store"]}
    assert (
        api.get("/api/v1/data-quality", expect=422, params={**p, "from": "2026-02-01"})["code"]
        == "invalid_date_range"
    )
    assert (
        api.get(
            "/api/v1/data-quality",
            expect=422,
            params={**p, "from": "2025-01-01", "to": "2026-03-01"},
        )["code"]
        == "invalid_date_range"
    )
    assert (
        api.get(
            "/api/v1/data-quality",
            expect=422,
            params={**p, "as_of": (T0 + timedelta(days=1)).isoformat()},
        )["code"]
        == "as_of_in_future"
    )
    other = Api(client, clock, create_tenant(app_engine, "Other", FixedClock(T0)))
    assert other.get("/api/v1/data-quality", expect=404, params=p)["code"] == "store_not_found"


# ---------------------------------------------------------------- batches, history, rows


def test_batch_list_filters_pages_and_summarizes(api: Api, shop: dict[str, str]) -> None:
    for day in range(1, 5):
        api.ingest(
            shop["store"],
            shop["daily"],
            csv_bytes(DAILY_HEADER, [(f"0{day}/02/2026", "MILK-400G", "1", "", "")]),
        )
    pending = api.upload(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("09/02/2026", "UNKNOWN", "1", "", "")]),
    )
    api.validate(pending["id"])
    base = f"/api/v1/import-batches?store_id={shop['store']}"
    page1 = api.get(base + "&limit=2")
    assert len(page1["items"]) == 2
    assert page1["items"][0]["id"] == pending["id"]  # newest first
    assert page1["next_cursor"]
    page2 = api.get(base + f"&limit=2&cursor={page1['next_cursor']}")
    page3 = api.get(base + f"&limit=2&cursor={page2['next_cursor']}")
    ids = [b["id"] for page in (page1, page2, page3) for b in page["items"]]
    assert len(ids) == len(set(ids)) == 5
    assert page3["next_cursor"] is None
    assert [b["state"] for b in api.get(base + "&state=validated")["items"]] == ["validated"]
    assert len(api.get(base + "&state=committed")["items"]) == 4
    item = page1["items"][0]
    assert item["source_file"]["content_sha256"]
    assert item["source_file"]["byte_size"] > 0
    assert (item["profile"]["name"], item["profile"]["version"]) == ("pos-daily", 1)
    assert item["latest_validation"]["rows_rejected"] == 1
    assert api.get(base + "&state=nonsense", expect=422)["code"] == "invalid_state_filter"
    assert api.get(base + "&cursor=garbage!", expect=422)["code"] == "invalid_cursor"


def test_batch_detail_lists_every_event_including_withdrawal(
    api: Api, shop: dict[str, str]
) -> None:
    content = csv_bytes(
        DAILY_HEADER,
        [("01/02/2026", "UNKNOWN", "1", "", ""), ("02/02/2026", "MILK-400G", "1", "", "")],
    )
    batch = api.upload(shop["store"], shop["daily"], content)
    api.validate(batch["id"])
    api.post(
        f"/api/v1/products/{shop['rice']}/aliases",
        {"source_system": "synthetic-pos", "kind": "code", "value": "unknown"},
    )
    api.validate(batch["id"])  # run 2 resolves the product
    api.commit(batch["id"], run=2)
    api.post(
        f"/api/v1/import-batches/{batch['id']}/retract",
        {"reason": "Synthetic: wrong period"},
        expect=200,
    )
    detail = api.get(f"/api/v1/import-batches/{batch['id']}")
    assert [e["type"] for e in detail["events"]] == [
        "uploaded",
        "validated",
        "validated",
        "committed",
        "retracted",
    ]
    assert [r["run_number"] for r in detail["runs"]] == [1, 2]
    assert [r["rows_rejected"] for r in detail["runs"]] == [1, 0]
    assert detail["retraction"]["reason"] == "Synthetic: wrong period"
    assert detail["state"] == "retracted"
    stamps = [e["at"] for e in detail["events"]]
    assert stamps == sorted(stamps)
    assert detail["events"][-1]["by"] == "analyst@synthetic.test"
    assert detail["source_file"]["content_sha256"]


def test_rejecting_a_batch_is_recorded_without_inventing_an_actor(
    api: Api, shop: dict[str, str]
) -> None:
    batch = api.upload(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "1", "", "")]),
    )
    api.validate(batch["id"])
    api.post(f"/api/v1/import-batches/{batch['id']}/reject", expect=200)
    events = api.get(f"/api/v1/import-batches/{batch['id']}")["events"]
    assert [e["type"] for e in events] == ["uploaded", "validated", "rejected"]
    assert events[-1]["by"] is None
    assert events[-1]["detail"] == {"actor": "not recorded"}


def test_raw_row_returns_exact_cells_with_header_names(api: Api, shop: dict[str, str]) -> None:
    batch = api.upload(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "  M400 ", "=2+2", "each", "")]),
    )
    api.validate(batch["id"])
    row = api.get(f"/api/v1/import-batches/{batch['id']}/raw-rows/3")
    assert row["cells"] == ["01/02/2026", "  M400 ", "=2+2", "each", ""]  # exact text
    assert row["header"] == list(DAILY_HEADER)
    assert (
        api.get(f"/api/v1/import-batches/{batch['id']}/raw-rows/99", expect=404)["code"]
        == "raw_row_not_found"
    )
    assert api.get(f"/api/v1/import-batches/{batch['id']}/raw-rows/0", expect=422)


def test_issue_codes_endpoint_explains_every_code(api: Api) -> None:
    from memreda.ingestion.domain.issues import IssueCode

    codes = api.get("/api/v1/issue-codes")
    assert {c["code"] for c in codes} == {c.value for c in IssueCode}
    assert all(c["title"] and c["meaning"] and c["remedy"] for c in codes)
    levels = {c["code"]: c["level"] for c in codes}
    assert levels["encoding_error"] == "file"
    assert levels["unknown_product"] == "row"


def test_unresolved_references_group_catalog_problems_of_pending_batches(
    api: Api, shop: dict[str, str]
) -> None:
    rows = [
        ("01/02/2026", "POS-X", "1", "", ""),
        ("02/02/2026", "POS-X", "2", "", ""),
        ("03/02/2026", "POS-Y", "1", "", ""),
        ("04/02/2026", "MILK-400G", "1", "crate", ""),
    ]
    batch = api.upload(shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows))
    api.validate(batch["id"])
    found = api.get(f"/api/v1/ingestion/unresolved-references?store_id={shop['store']}")
    by = {(f["code"], f["raw_value"]): f for f in found}
    assert by[("unknown_product", "POS-X")]["occurrences"] == 2
    assert by[("unknown_product", "POS-X")]["first_line"] == 3
    assert by[("unknown_product", "POS-Y")]["occurrences"] == 1
    assert by[("unknown_unit", "crate")]["batch_ids"] == [batch["id"]]
    api.post(f"/api/v1/import-batches/{batch['id']}/reject", expect=200)
    assert api.get(f"/api/v1/ingestion/unresolved-references?store_id={shop['store']}") == []


def test_profiles_list_returns_latest_versions_and_filters_by_kind(
    api: Api, shop: dict[str, str]
) -> None:
    api.profile(daily_profile(date_format="%Y-%m-%d"), "pos-daily")  # version 2
    latest = api.get("/api/v1/mapping-profiles")
    assert {(p["name"], p["version"]) for p in latest} == {("pos-daily", 2), ("stock-count", 1)}
    everything = api.get("/api/v1/mapping-profiles?latest_only=false")
    assert {(p["name"], p["version"]) for p in everything} >= {
        ("pos-daily", 1),
        ("pos-daily", 2),
    }
    only = api.get("/api/v1/mapping-profiles?kind=inventory_snapshot")
    assert [p["name"] for p in only] == ["stock-count"]


# ---------------------------------------------------------------- catalog read models


def test_product_search_matches_sku_name_and_alias_and_escapes_wildcards(
    api: Api, shop: dict[str, str]
) -> None:
    api.post("/api/v1/products", {"sku": "ODD-1", "name": "Juice 100% pure_x", "base_unit": "each"})

    def search(q: str) -> list[str]:
        return [p["sku"] for p in api.get("/api/v1/products", params={"q": q})]

    assert search("milk") == ["MILK-400G"]  # SKU, case-insensitive
    assert search("product rice") == ["RICE-KG"]  # name
    assert search("m400") == ["MILK-400G"]  # alias
    assert search("  rice-KG ") == ["RICE-KG"]  # trimmed, case-insensitive
    assert search("rice kg") == []  # substring search only: no fuzzy matching
    assert search("%") == ["ODD-1"]  # a literal percent, not "match everything"
    assert search("_") == ["ODD-1"]  # a literal underscore, not "any one character"
    assert search("nothing-like-this") == []
    assert len(api.get("/api/v1/products")) == 4
    too_long = api.get("/api/v1/products", params={"q": "x" * 101}, expect=422)
    assert too_long["code"] == "validation_error"  # rejected by the route before the service


def test_catalog_summary_and_findings_state_gaps_without_blocking_anything(
    api: Api, shop: dict[str, str]
) -> None:
    sup = api.post("/api/v1/suppliers", {"code": "SUP-1", "name": "Synthetic Supplies"})["id"]
    api.post("/api/v1/suppliers", {"code": "SUP-IDLE", "name": "Synthetic Idle"})
    terms = {
        "pack_size_base_qty": "24",
        "moq_packs": 1,
        "unit_cost_minor": 100_000,
        "lead_time_days_min": 1,
        "lead_time_days_max": 3,
    }
    api.post(
        f"/api/v1/suppliers/{sup}/product-terms",
        {**terms, "product_id": shop["milk"], "valid_from": "2026-01-01"},
    )
    api.post(
        f"/api/v1/suppliers/{sup}/product-terms",
        {**terms, "product_id": shop["rice"], "valid_from": "2025-01-01", "valid_to": "2025-12-31"},
    )
    summary = api.get("/api/v1/catalog/summary")
    assert summary == {
        "stores": 1,
        "products": 3,
        "suppliers": 2,
        "aliases": 1,
        "unit_conversions": 1,
        "supplier_terms": 2,
        "products_without_alias": 2,
        "products_without_supplier_terms": 1,
    }
    findings = {(f["code"], f["label"]): f for f in api.get("/api/v1/catalog/findings")}
    assert ("no_current_supplier_terms", "RICE-KG") in findings
    assert findings[("no_current_supplier_terms", "RICE-KG")]["severity"] == "warning"
    assert ("product_without_alias", "SOAP-BAR") in findings
    assert ("product_without_supplier_terms", "SOAP-BAR") in findings
    assert ("supplier_without_terms", "SUP-IDLE") in findings
    assert ("product_without_alias", "MILK-400G") not in findings


def test_product_supplier_terms_show_validity_and_lead_times(
    api: Api, shop: dict[str, str]
) -> None:
    sup = api.post("/api/v1/suppliers", {"code": "SUP-1", "name": "Synthetic Supplies"})["id"]
    base = {
        "product_id": shop["milk"],
        "pack_size_base_qty": "24",
        "moq_packs": 2,
        "unit_cost_minor": 960_000,
        "lead_time_days_min": 2,
        "lead_time_days_max": 4,
    }
    api.post(
        f"/api/v1/suppliers/{sup}/product-terms",
        {**base, "valid_from": "2025-01-01", "valid_to": "2025-12-31"},
    )
    api.post(
        f"/api/v1/suppliers/{sup}/product-terms",
        {**base, "valid_from": "2026-01-01", "valid_to": "2026-03-31"},
    )
    api.post(f"/api/v1/suppliers/{sup}/product-terms", {**base, "valid_from": "2026-04-01"})
    page = api.get(f"/api/v1/products/{shop['milk']}/supplier-terms")
    assert page["as_of_date"] == "2026-03-02"
    assert [t["validity"] for t in page["terms"]] == ["expired", "current", "future"]
    first = page["terms"][1]
    assert (first["supplier_code"], first["pack_size_base_qty"], first["moq_packs"]) == (
        "SUP-1",
        "24",
        2,
    )
    assert (first["lead_time_days_min"], first["lead_time_days_max"]) == (2, 4)
    assert api.get(f"/api/v1/products/{uuid4()}/supplier-terms", expect=404)["code"] == (
        "product_not_found"
    )
    assert api.get(f"/api/v1/products/{shop['soap']}/supplier-terms")["terms"] == []


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/me",
        "/api/v1/catalog/summary",
        "/api/v1/catalog/findings",
        "/api/v1/issue-codes",
        "/api/v1/mapping-profiles",
        "/api/v1/import-batches",
    ],
)
def test_viewers_may_read_and_unauthenticated_callers_may_not(
    client: TestClient, clock: FixedClock, tenant_id: UUID, path: str
) -> None:
    viewer = Api(client, clock, tenant_id, roles=(Role.VIEWER,))
    assert viewer.call("GET", path).status_code == 200
    assert client.get(path).status_code == 401
