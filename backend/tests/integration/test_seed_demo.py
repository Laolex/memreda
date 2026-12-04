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
from memreda.seed import (
    EXPECTED_BATCHES,
    FORECAST_SKUS,
    SeedReport,
    demo_tenant_id,
    seed_demo,
)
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


# ---------------------------------------------------------------- the forecasting store (task 7)
def forecast_store(demo_api: Api) -> str:
    stores = {s["code"]: s["id"] for s in demo_api.get("/api/v1/stores")}
    return str(stores["DEMO-LAGOS-02"])


def forecast_products(demo_api: Api) -> dict[str, str]:
    products = demo_api.get("/api/v1/products", params={"limit": 100})
    return {p["sku"]: p["id"] for p in products if p["sku"].startswith("DEMO-FC-")}


def yesterday(clock: FixedClock) -> str:
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    return (clock.now().astimezone(ZoneInfo("Africa/Lagos")).date() - timedelta(days=1)).isoformat()


@pytest.mark.invariant("I-D19")
@pytest.mark.invariant("I-F18")
@pytest.mark.invariant("I-F21")
def test_every_forecasting_sku_reaches_its_intended_outcome(
    demo_api: Api, clock: FixedClock
) -> None:
    """The dataset is built from known processes; the preview must classify each one as built.

    This checks the dataset and the gates against each other. It says nothing about forecast
    accuracy: the data is synthetic.
    """
    ids = forecast_products(demo_api)
    assert set(ids) == {sku for sku, *_ in FORECAST_SKUS}
    order = [ids[sku] for sku, *_ in FORECAST_SKUS]
    body = demo_api.post(
        "/api/v1/forecast-previews",
        {
            "store_id": forecast_store(demo_api),
            "product_ids": order,
            "origin_date": yesterday(clock),
            "compare": {"origins": 0},
        },
        expect=200,
    )
    assert body["data_origin"] == "demonstration"
    got = {s["product"]["sku"]: s for s in body["series"]}
    assert [s["product"]["id"] for s in body["series"]] == order
    actual = {sku: got[sku]["reason_code"] or got[sku]["outcome"] for sku in got}
    expected = {sku: outcome for sku, _name, _unit, _code, outcome in FORECAST_SKUS}
    assert actual == expected


def test_the_forecasting_skus_show_the_states_they_were_built_to_show(
    demo_api: Api, clock: FixedClock
) -> None:
    ids = forecast_products(demo_api)
    body = demo_api.post(
        "/api/v1/forecast-previews",
        {
            "store_id": forecast_store(demo_api),
            "product_ids": [ids[s] for s in ("DEMO-FC-GAPPY", "DEMO-FC-STOCKOUT", "DEMO-FC-NEWSKU",
                                            "DEMO-FC-KG", "DEMO-FC-INTERMIT", "DEMO-FC-COLD")],
            "origin_date": yesterday(clock),
            "compare": {"origins": 0},
        },
        expect=200,
    )  # fmt: skip
    got = {s["product"]["sku"]: s for s in body["series"]}

    def flags(sku: str) -> set[str]:
        return {f["code"] for f in got[sku]["primary"]["flags"]}

    def states(sku: str) -> set[str]:
        return {h["state"] for h in got[sku]["history"]}

    # missing upload days stay missing, never zero
    assert got["DEMO-FC-GAPPY"]["data_summary"]["n_missing"] >= 20
    assert "masked_missing" in states("DEMO-FC-GAPPY")
    # the stockout run is excluded, not read as low demand
    assert got["DEMO-FC-STOCKOUT"]["data_summary"]["n_censored"] == 10
    assert "censored_days_excluded" in flags("DEMO-FC-STOCKOUT")
    # claimed zeros before the first sale are pre-exposure, and the forecast says so. All history
    # was searched for an earlier sale (none exists), so this is not the degraded window-only case.
    newsku = got["DEMO-FC-NEWSKU"]
    assert newsku["data_summary"]["leading_days_masked"] == 120
    assert newsku["data_summary"]["exposure_basis"] == "all_history"
    assert {"leading_days_masked", "exposure_unestablished"} <= flags("DEMO-FC-NEWSKU")
    assert "exposure_window_only" not in flags("DEMO-FC-NEWSKU")
    assert newsku["primary"]["degraded"] is False
    # a weight-based product keeps fractional quantities
    kg = got["DEMO-FC-KG"]
    assert kg["product"]["is_discrete"] is False
    assert any("." in h["quantity_base_qty"] for h in kg["history"] if h["quantity_base_qty"])
    # a product that sells on some days is classed as such
    assert got["DEMO-FC-INTERMIT"]["data_summary"]["series_class"] in {"intermittent", "lumpy"}
    assert "intermittent_demand" in flags("DEMO-FC-INTERMIT")
    # cold start: the claimed zeros before its first sale do not count as history
    assert got["DEMO-FC-COLD"]["data_summary"]["n_pre_exposure"] == 120


def test_the_forecasting_store_supports_a_baseline_comparison(
    demo_api: Api, clock: FixedClock
) -> None:
    ids = forecast_products(demo_api)
    produced = [sku for sku, *_rest, outcome in FORECAST_SKUS if outcome == "produced"]
    body = demo_api.post(
        "/api/v1/forecast-previews",
        {
            "store_id": forecast_store(demo_api),
            "product_ids": [ids[s] for s in produced],
            "origin_date": yesterday(clock),
            "compare": {"origins": 4},
        },
        expect=200,
    )
    comparison = body["comparison"]
    assert comparison["evidence_class"] == "A_statistical_rolling_origin"
    assert comparison["optimistic"] is True
    pooled = comparison["comparisons"]["seasonal_naive"]["pooled"]
    assert pooled["withheld"] is False
    assert pooled["skill_interval"] is not None


def test_the_demo_run_is_stored_once_through_the_pipeline_and_labelled(
    seeded: SeedReport, demo_settings: Settings, app_engine: Engine, clock: FixedClock,
    seed_key: str,
) -> None:  # fmt: skip
    """``seed-demo-run`` stores a real run for the forecasting store as a service account; a
    second call on the same data returns it (idempotent request id)."""
    from datetime import timedelta

    from memreda.seed import seed_demo_run

    clock.advance(timedelta(seconds=1))  # a run reads strictly before now (I-D11)
    first = seed_demo_run(demo_settings, app_engine, clock, key=seed_key)
    assert first is not None
    assert first.created
    run = first.run
    assert run.data_origin == "demonstration"
    assert run.requested_by == "demo-seeder"
    assert run.actor_kind == "service"
    assert run.store_id == seeded.forecast_store_id
    assert run.series_requested == len(FORECAST_SKUS)
    intended = sum(1 for *_, outcome in FORECAST_SKUS if outcome == "produced")
    assert run.series_produced == intended  # the seeder's documented outcomes, unchanged
    again = seed_demo_run(demo_settings, app_engine, clock, key=seed_key)
    assert again is not None
    assert not again.created
    assert again.run.id == run.id


def test_no_demo_run_without_a_demo_tenant(
    demo_settings: Settings, app_engine: Engine, clock: FixedClock
) -> None:
    from memreda.seed import seed_demo_run

    assert seed_demo_run(demo_settings, app_engine, clock, key=f"absent-{uuid4()}") is None
