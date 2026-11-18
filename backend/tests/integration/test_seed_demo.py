"""The demonstration seeder: labelled, isolated, idempotent, and faithful to its claims."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from memreda.app import create_app
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.tenancy import DataOrigin
from memreda.core.tenants import create_tenant
from memreda.seed import EXPECTED_BATCHES, SeedReport, demo_tenant_id, seed_demo
from tests.factories import DEV_SECRET, T0
from tests.integration.ingestion_support import Api


@pytest.fixture
def demo_settings(db_settings: Settings, tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        db_name=db_settings.db_name,
        dev_auth_enabled=True,
        dev_auth_secret=SecretStr(DEV_SECRET),
        object_store_path=tmp_path / "objects",
    )


@pytest.fixture
def seed_key() -> str:
    """A key unique to this test, so each test seeds its own isolated demo tenant."""
    return f"test-demo-{uuid4()}"


@pytest.fixture
def seeded(
    demo_settings: Settings, app_engine: Engine, clock: FixedClock, seed_key: str
) -> SeedReport:
    return seed_demo(demo_settings, app_engine, clock, key=seed_key)


@pytest.fixture
def demo_api(
    seeded: SeedReport, demo_settings: Settings, app_engine: Engine, clock: FixedClock
) -> Any:
    app = create_app(demo_settings, engine=app_engine, clock=clock)
    with TestClient(app) as client:
        yield Api(client, clock, seeded.tenant_id)


@pytest.mark.invariant("I-D19")
def test_the_seed_creates_a_labelled_demonstration_tenant(
    seeded: SeedReport, demo_api: Api
) -> None:
    me = demo_api.get("/api/v1/me")
    assert me["data_origin"] == "demonstration"
    assert "demonstration" in me["tenant_name"].lower()
    assert seeded.batches == EXPECTED_BATCHES
    batches = demo_api.get("/api/v1/import-batches?limit=50")["items"]
    assert len(batches) == EXPECTED_BATCHES
    assert {b["origin"] for b in batches} == {"seed"}
    assert all("demo" in (b["original_filename"] or "") for b in batches)
    assert {b["created_by"] for b in batches} == {"demo-seeder"}
    products = demo_api.get("/api/v1/products")
    assert products
    assert all(p["sku"].startswith("DEMO-") and "Demo" in p["name"] for p in products)


def test_the_seed_is_idempotent_and_never_duplicates_data(
    seeded: SeedReport,
    demo_settings: Settings,
    app_engine: Engine,
    clock: FixedClock,
    demo_api: Api,
    seed_key: str,
) -> None:
    assert seeded.already_present is False
    again = seed_demo(demo_settings, app_engine, clock, key=seed_key)
    assert (again.already_present, again.tenant_id) == (True, seeded.tenant_id)
    assert len(demo_api.get("/api/v1/import-batches?limit=50")["items"]) == EXPECTED_BATCHES


def test_the_seed_contains_every_state_the_screens_must_explain(demo_api: Api) -> None:
    items = demo_api.get("/api/v1/import-batches?limit=50")["items"]
    by_file = {b["original_filename"]: b for b in items}
    assert by_file["demo_daily_day31_pending.csv"]["state"] == "validated"  # not committed
    assert by_file["demo_receipt_lines_wrong_store.csv"]["state"] == "retracted"
    assert by_file["demo_receipt_lines_wrong_store.csv"]["retraction"]["reason"].startswith("Demo")
    partial = by_file["demo_daily_week3-4.csv"]
    assert partial["state"] == "committed"
    assert partial["latest_validation"]["rows_rejected"] == 3
    rejected = {i["code"] for i in demo_api.issues(partial["id"], severity="error")}
    assert rejected == {"unknown_product", "invalid_number", "negative_quantity"}
    assert demo_api.get("/api/v1/catalog/findings")  # catalog gaps are present
    unresolved = demo_api.get("/api/v1/ingestion/unresolved-references")
    assert {u["raw_value"] for u in unresolved} == {"POS-2001", "POS-2002"}


@pytest.mark.invariant("I-D18")
def test_the_seeded_quality_view_has_gaps_zeros_and_a_stockout(demo_api: Api) -> None:
    store = demo_api.get("/api/v1/stores")[0]["id"]
    page = demo_api.get("/api/v1/data-quality", params={"store_id": store})
    totals = page["totals"]
    assert (
        totals["observed_days"] + totals["observed_zero_days"] + totals["missing_days"]
        == (totals["product_days"])
    )
    assert totals["missing_days"] > 0  # unknown days exist and are not counted as zero
    assert totals["observed_zero_days"] > 0  # a claimed week gives true zeros
    assert totals["possibly_censored_days"] >= 1
    assert page["pending_batches"] == 1
    assert len(page["coverage_records"]) == 1
    assert {b["origin"] for b in page["batches"]} == {"seed"}


def test_the_seed_does_not_touch_live_tenants(
    seeded: SeedReport, app_engine: Engine, client: TestClient, clock: FixedClock
) -> None:
    live = Api(client, clock, create_tenant(app_engine, "Synthetic live", FixedClock(T0)))
    assert live.get("/api/v1/me")["data_origin"] == "live"
    assert live.get("/api/v1/products") == []
    assert live.get("/api/v1/import-batches")["items"] == []
    assert live.get("/api/v1/catalog/summary")["products"] == 0


def test_an_incomplete_earlier_seed_is_skipped_not_trusted(
    demo_settings: Settings, app_engine: Engine, clock: FixedClock, seed_key: str
) -> None:
    """Tenants cannot be deleted, so a half-seeded one stays; the next seed uses a new id
    instead of reporting 'already present'."""
    half = demo_tenant_id(0, seed_key)
    create_tenant(
        app_engine, "Half seeded", clock, tenant_id=half, data_origin=DataOrigin.DEMONSTRATION
    )
    report = seed_demo(demo_settings, app_engine, clock, key=seed_key)
    assert report.already_present is False
    assert report.tenant_id == demo_tenant_id(1, seed_key)
    assert report.incomplete_tenants == (half,)
    assert report.batches == EXPECTED_BATCHES
    again = seed_demo(demo_settings, app_engine, clock, key=seed_key)
    assert (again.already_present, again.tenant_id) == (True, report.tenant_id)
    assert again.incomplete_tenants == (half,)
