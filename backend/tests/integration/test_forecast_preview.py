"""Forecast preview over HTTP and PostgreSQL (task 6). All data is synthetic.

The central test replays a request at a fixed knowledge time after late batches, a late coverage
claim and a retraction, and requires a byte-identical answer (I-F1, I-D11, I-F22).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from memreda.core.clock import FixedClock
from memreda.core.identity import Role
from memreda.core.tenancy import DataOrigin
from memreda.core.tenants import create_tenant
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

ORIGIN = date(2026, 3, 1)  # the store-local date of the test clock is 2026-03-02
DAYS = 182
FIRST = ORIGIN - timedelta(days=DAYS - 1)
WEEKLY = (10, 12, 8, 9, 15, 20, 5)  # Monday..Sunday, a synthetic weekly rhythm


def dmy(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def day_offset(offset: int) -> date:
    """``offset`` days before the origin (0 is the origin itself)."""
    return ORIGIN - timedelta(days=offset)


def weekly_qty(d: date, salt: int = 0) -> int:
    return WEEKLY[d.weekday()] + (d.toordinal() * 7 + salt) % 3


def between(far: int, near: int) -> Callable[[date], bool]:
    """True for days ``far`` to ``near`` days before the origin (inclusive)."""
    return lambda d: day_offset(far) <= d <= day_offset(near)


def sales_rows(
    code: str,
    *,
    first: date = FIRST,
    last: date = ORIGIN,
    skip: Callable[[date], bool] = lambda d: False,
    qty: Callable[[date], int] = weekly_qty,
) -> list[tuple[Any, ...]]:
    rows = []
    d = first
    while d <= last:
        if not skip(d):
            rows.append((dmy(d), code, qty(d), "", ""))
        d += timedelta(days=1)
    return rows


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    return {
        "store": api.store(),
        "daily": api.profile(daily_profile(), "pos-daily"),
        "stock": api.profile(inventory_profile(), "stock-count"),
    }


def new_product(api: Api, sku: str, base_unit: str = "each") -> str:
    return api.product(sku, base_unit=base_unit, aliases=(sku,))


def ingest(
    api: Api,
    shop: dict[str, str],
    rows: list[tuple[Any, ...]],
    *,
    store: str | None = None,
    coverage: tuple[str, str] | None = None,
) -> dict[str, Any]:
    result = api.ingest(
        store or shop["store"], shop["daily"], csv_bytes(DAILY_HEADER, rows), coverage=coverage
    )
    assert isinstance(result, dict)
    return result


def preview(
    api: Api,
    shop: dict[str, str],
    products: list[str],
    *,
    store: str | None = None,
    origin: str = ORIGIN.isoformat(),
    expect: int = 200,
    **extra: Any,
) -> dict[str, Any]:
    body = {
        "store_id": store or shop["store"],
        "product_ids": products,
        "origin_date": origin,
        **extra,
    }
    result = api.post("/api/v1/forecast-previews", body, expect=expect)
    assert isinstance(result, dict)
    return result


def by_sku(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["product"]["sku"]: s for s in body["series"]}


def history(series: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {h["date"]: h for h in series["history"]}


# ---------------------------------------------------------------- the basic shape
def test_a_healthy_product_is_forecast_with_a_baseline_and_full_provenance(
    api: Api, shop: dict[str, str]
) -> None:
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    body = preview(api, shop, [milk], compare={"origins": 0})
    assert body["persisted"] is False
    assert body["value_kind"] == "estimated"
    assert body["data_origin"] == "live"
    assert body["status"] == "completed"
    assert body["counts"] == {"requested": 1, "produced": 1, "not_produced": 0}
    assert body["comparison"] is None
    assert body["quantile_grid"]["id"] == "q9-v1"
    assert body["quantile_grid"]["levels"][4] == "0.500000"
    [series] = body["series"]
    assert series["outcome"] == "produced"
    primary, baseline = series["primary"], series["baseline"]
    # rule_v1 (active since task 20a): a smooth product in a discrete unit is negbin's
    assert body["policy"]["policy_id"] == "rule_v1"
    assert (primary["model_id"], primary["requested_model"]) == ("negbin", "negbin")
    assert baseline["model_id"] == "historical_mean"
    assert len(primary["forecast"]) == 14
    first = primary["forecast"][0]
    assert first["target_date"] == (ORIGIN + timedelta(days=1)).isoformat()
    assert list(first["quantiles"]) == [
        "0.01",
        "0.05",
        "0.10",
        "0.25",
        "0.50",
        "0.75",
        "0.90",
        "0.95",
        "0.99",
    ]
    qs = [int(v) for v in first["quantiles"].values()]
    assert qs == sorted(qs)
    assert first["median_base_qty"] == first["quantiles"]["0.50"]
    codes = {f["code"] for f in primary["flags"]}
    assert "params_default_unvalidated" in codes
    # negbin defines windows, but previews and runs compute none until task 24 (design 4.3)
    assert primary["windows"] == []
    assert primary["windows_unavailable_reason"] == "deferred_performance"
    prov = series["provenance"]
    assert len(prov["input_sha256"]) == 64
    assert prov["input_format"] == "fcast-input-v1"
    assert len(prov["input_batch_ids"]) == 1
    assert series["data_summary"]["n_usable"] == 182
    assert len(body["content_sha256"]) == 64
    meta = body["run_metadata"]
    assert "platform" in meta
    if meta["code_version"] == "unknown":
        assert "code_version_unknown" in meta["flags"]


def test_flags_always_carry_their_plain_language_text_and_severity(
    api: Api, shop: dict[str, str]
) -> None:
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    body = preview(api, shop, [milk], compare={"origins": 0})
    for role in (body["series"][0]["primary"], body["series"][0]["baseline"] or {"flags": []}):
        for flag in role["flags"]:
            assert flag["severity"] in {"info", "caution", "degraded"}
            assert flag["text"].endswith(".")


# ---------------------------------------------------------------- completeness (I-F18)
@pytest.mark.invariant("I-F18")
@pytest.mark.invariant("I-F21")
def test_every_requested_product_appears_once_in_order_whatever_its_outcome(
    api: Api, shop: dict[str, str]
) -> None:
    healthy = new_product(api, "HEALTHY")
    nodata = new_product(api, "NODATA")
    nodemand = new_product(api, "NODEMAND")
    stale = new_product(api, "STALE")
    rows = (
        sales_rows("HEALTHY")
        + sales_rows("NODEMAND", first=day_offset(40), qty=lambda d: 0)
        + sales_rows("STALE", last=day_offset(20))
    )
    ingest(api, shop, rows)
    order = [stale, nodata, healthy, nodemand]
    body = preview(api, shop, order, compare={"origins": 0})
    assert [s["product"]["id"] for s in body["series"]] == order
    result = {s["product"]["sku"]: s for s in body["series"]}
    assert result["HEALTHY"]["outcome"] == "produced"
    assert result["NODATA"]["reason_code"] == "cold_start"
    assert result["NODEMAND"]["reason_code"] == "no_demand_observed"
    assert result["STALE"]["reason_code"] == "stale_history"
    assert body["status"] == "completed_with_failures"
    assert body["counts"] == {"requested": 4, "produced": 1, "not_produced": 3}
    for sku in ("NODATA", "NODEMAND", "STALE"):
        s = result[sku]
        assert s["outcome"] == "not_produced"
        assert s["primary"]["forecast"] == []  # no distribution, and no zero line either
        assert s["baseline"] is None
        assert s["reason_text"]
        assert s["primary"]["reason_code"] == s["reason_code"]
    assert "not the same as zero demand" in result["NODEMAND"]["reason_text"]
    assert result["NODEMAND"]["data_summary"]["n_positive"] == 0


# ---------------------------------------------------------------- missing is not zero
@pytest.mark.invariant("I-D5")
@pytest.mark.invariant("I-F7")
def test_a_gap_is_missing_without_a_claim_and_a_true_zero_only_inside_one(
    api: Api, shop: dict[str, str]
) -> None:
    milk = new_product(api, "MILK")
    gap = between(25, 20)  # six missing days
    open_store = shop["store"]
    claimed_store = api.store("LAGOS-02")
    ingest(api, shop, sales_rows("MILK", skip=gap))
    ingest(
        api,
        shop,
        sales_rows("MILK", skip=gap),
        store=claimed_store,
        coverage=(FIRST.isoformat(), ORIGIN.isoformat()),
    )
    plain = by_sku(preview(api, shop, [milk], store=open_store, compare={"origins": 0}))["MILK"]
    claimed = by_sku(preview(api, shop, [milk], store=claimed_store, compare={"origins": 0}))[
        "MILK"
    ]
    for offset in range(20, 26):
        day = day_offset(offset).isoformat()
        missing, zero = history(plain)[day], history(claimed)[day]
        assert (missing["state"], missing["quantity_base_qty"]) == ("masked_missing", None)
        assert (zero["state"], zero["quantity_base_qty"], zero["from_coverage"]) == (
            "usable_zero",
            "0",
            True,
        )
    assert plain["data_summary"]["n_missing"] == 6
    assert claimed["data_summary"]["n_missing"] == 0
    assert plain["data_summary"]["n_usable"] + 6 == claimed["data_summary"]["n_usable"]
    assert claimed["data_summary"]["zero_from_coverage_share"] == 1.0
    assert claimed["provenance"]["input_sha256"] != plain["provenance"]["input_sha256"]
    assert len(claimed["provenance"]["input_batch_ids"]) == 1  # the claiming batch is named


# ---------------------------------------------------------------- censoring
@pytest.mark.invariant("I-F8")
def test_days_with_a_zero_stock_count_are_excluded_and_their_sales_are_never_used(
    api: Api, shop: dict[str, str]
) -> None:
    milk = new_product(api, "MILK")
    stockout = {day_offset(o) for o in range(21, 31)}
    ingest(api, shop, sales_rows("MILK", qty=lambda d: 999 if d in stockout else weekly_qty(d)))
    counts = [(d.isoformat(), "MILK", 0 if d in stockout else 25) for d in sorted(stockout)] + [
        (day_offset(o).isoformat(), "MILK", 25) for o in range(31, 61)
    ]
    api.ingest(shop["store"], shop["stock"], csv_bytes(INVENTORY_HEADER, counts))
    series = by_sku(preview(api, shop, [milk], compare={"origins": 0}))["MILK"]
    hist = history(series)
    for day in stockout:
        assert hist[day.isoformat()]["state"] == "masked_censored"
        assert hist[day.isoformat()]["quantity_base_qty"] is None  # the 999 never leaves the server
        assert hist[day.isoformat()]["censoring"] == "possibly_censored"
    assert hist[day_offset(40).isoformat()]["censoring"] == "no_stockout_observed"
    assert series["data_summary"]["n_censored"] == 10
    flags = {f["code"] for f in series["primary"]["flags"]}
    assert {"censored_days_excluded", "stockouts_undetectable"} <= flags
    top = max(int(q) for d in series["primary"]["forecast"] for q in d["quantiles"].values())
    assert top < 999


# ---------------------------------------------------------------- the knowledge-time leakage test
@pytest.mark.invariant("I-F1")
@pytest.mark.invariant("I-D11")
@pytest.mark.invariant("I-F22")
def test_a_preview_at_a_fixed_knowledge_time_ignores_late_batches_claims_and_retractions(
    api: Api, shop: dict[str, str]
) -> None:
    p = new_product(api, "P-LEAK")
    new_product(api, "Q-LEAK")  # the claiming batch needs a known product
    gap1 = between(15, 11)  # filled late by sales
    gap2 = between(10, 6)  # claimed late as zero
    base = ingest(api, shop, sales_rows("P-LEAK", skip=lambda d: gap1(d) or gap2(d)))
    known = base["batch"]["committed_at"]
    before = preview(api, shop, [p], as_of=known, compare={"origins": 2})
    assert before["series"][0]["outcome"] == "produced"
    assert before["as_of"] == known

    late_sales = ingest(api, shop, sales_rows("P-LEAK", first=day_offset(15), last=day_offset(11)))
    claim = ingest(
        api,
        shop,
        [(dmy(day_offset(8)), "Q-LEAK", 3, "", "")],
        coverage=(day_offset(10).isoformat(), day_offset(6).isoformat()),
    )
    middle = preview(api, shop, [p], as_of=claim["batch"]["committed_at"], compare={"origins": 2})
    api.post(
        f"/api/v1/import-batches/{base['batch']['id']}/retract",
        {"reason": "Synthetic: wrong file"},
        expect=200,
    )

    # The same request at the same knowledge time returns the same bytes (I-F22).
    after = preview(api, shop, [p], as_of=known, compare={"origins": 2})
    assert after == before
    assert after["content_sha256"] == before["content_sha256"]

    # The test is not vacuous: later knowledge times do see the late information.
    hist_before, hist_middle = history(before["series"][0]), history(middle["series"][0])
    filled, claimed = day_offset(13).isoformat(), day_offset(8).isoformat()
    assert hist_before[filled]["state"] == "masked_missing"
    assert hist_middle[filled]["state"] == "usable_positive"
    assert hist_before[claimed]["state"] == "masked_missing"
    assert (hist_middle[claimed]["state"], hist_middle[claimed]["from_coverage"]) == (
        "usable_zero",
        True,
    )
    assert middle["content_sha256"] != before["content_sha256"]
    ids_before = set(before["series"][0]["provenance"]["input_batch_ids"])
    ids_middle = set(middle["series"][0]["provenance"]["input_batch_ids"])
    assert ids_before == {base["batch"]["id"]}
    assert ids_middle == {base["batch"]["id"], late_sales["batch"]["id"], claim["batch"]["id"]}

    # And after the retraction the latest knowledge time no longer has the withdrawn file.
    latest = preview(api, shop, [p], compare={"origins": 0})
    assert latest["series"][0]["outcome"] == "not_produced"
    assert latest["content_sha256"] != before["content_sha256"]


@pytest.mark.invariant("I-F12")
def test_a_products_forecast_does_not_depend_on_the_other_products_or_their_order(
    api: Api, shop: dict[str, str]
) -> None:
    a, b, c = (new_product(api, sku) for sku in ("ALPHA", "BRAVO", "CHARLIE"))
    ingest(
        api,
        shop,
        sales_rows("ALPHA")
        + sales_rows("BRAVO", qty=partial(weekly_qty, salt=1))
        + sales_rows("CHARLIE", qty=partial(weekly_qty, salt=2)),
    )
    known = api.get("/api/v1/me")["server_time"]  # one knowledge time for all three requests

    def alpha(body: dict[str, Any]) -> dict[str, Any]:
        [found] = [s for s in body["series"] if s["product"]["sku"] == "ALPHA"]
        return {
            "input": found["provenance"]["input_sha256"],
            "seed": found["provenance"]["series_seed"],
            "primary": found["primary"]["output_sha256"],
            "baseline": found["baseline"]["output_sha256"],
            "forecast": found["primary"]["forecast"],
        }

    alone = alpha(preview(api, shop, [a], as_of=known, compare={"origins": 0}))
    first = alpha(preview(api, shop, [a, b, c], as_of=known, compare={"origins": 0}))
    last = alpha(preview(api, shop, [c, b, a], as_of=known, compare={"origins": 0}))
    assert alone == first == last


@pytest.mark.invariant("I-F22")
def test_the_same_request_gives_the_same_answer_and_a_different_seed_changes_only_the_seed(
    api: Api, shop: dict[str, str]
) -> None:
    milk = new_product(api, "MILK")
    done = ingest(api, shop, sales_rows("MILK"))
    known = done["batch"]["committed_at"]
    first = preview(api, shop, [milk], as_of=known)
    second = preview(api, shop, [milk], as_of=known)
    assert first == second
    other = preview(api, shop, [milk], as_of=known, seed=99)
    assert other["content_sha256"] != first["content_sha256"]  # the seed is part of the request
    assert other["seed"] == 99
    # the baselines draw nothing, so no forecast depends on the seed
    assert (
        other["series"][0]["primary"]["output_sha256"]
        == first["series"][0]["primary"]["output_sha256"]
    )
    assert (
        other["series"][0]["baseline"]["output_sha256"]
        == first["series"][0]["baseline"]["output_sha256"]
    )
    assert (
        other["series"][0]["provenance"]["input_sha256"]
        == first["series"][0]["provenance"]["input_sha256"]
    )


# ---------------------------------------------------------------- the baseline comparison
def test_the_comparison_is_class_a_labelled_optimistic_and_withholds_small_groups(
    api: Api, shop: dict[str, str]
) -> None:
    skus = [f"SKU-{i}" for i in range(6)]
    ids = [new_product(api, sku) for sku in skus]
    ingest(
        api,
        shop,
        [r for i, sku in enumerate(skus) for r in sales_rows(sku, qty=partial(weekly_qty, salt=i))],
    )
    body = preview(api, shop, ids, compare={"origins": 4, "spacing_days": 7}, horizon_days=14)
    comparison = body["comparison"]
    assert comparison["evidence_class"] == "A_statistical_rolling_origin"
    assert comparison["optimistic"] is True
    assert comparison["notice"]["code"] == "L-E1"
    assert comparison["baseline_id"] == "historical_mean"
    assert comparison["n_series"] == 6
    assert len(body["comparison_sha256"]) == 64
    pooled = comparison["comparisons"]["seasonal_naive"]["pooled"]
    assert pooled["withheld"] is False
    assert pooled["n_common_targets"] == 6 * 4 * 14
    assert pooled["skill"]["value"] is not None
    # a strong weekly rhythm is exactly what a weekday-blind reference cannot follow: this checks
    # the harness on synthetic data. It is not an accuracy claim about any real retailer.
    assert float(pooled["skill"]["value"]) > 0
    # a group of 96 targets is below the 200 needed: counts only, never a number
    small = comparison["comparisons"]["seasonal_naive"]["horizon:4-7"]
    assert small["withheld"] is True
    assert small["skill"]["value"] is None
    assert small["skill"]["null_reason"] == "too_few_targets"
    metrics = comparison["metrics"]["seasonal_naive"]
    assert metrics["uncensored_unverified"]["withheld"] is False
    assert metrics["censored"]["withheld"] is True


def test_comparison_can_be_switched_off(api: Api, shop: dict[str, str]) -> None:
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    assert preview(api, shop, [milk], compare={"origins": 0})["comparison"] is None


# ---------------------------------------------------------------- tenancy and roles
def test_another_tenants_ids_are_not_found(
    api: Api, shop: dict[str, str], client: TestClient, clock: FixedClock, app_engine: Engine
) -> None:
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    other = Api(client, clock, create_tenant(app_engine, "Other synthetic tenant", FixedClock(T0)))
    their_store = other.store()
    their_product = other.product("THEIRS")
    for store, product, code in (
        (shop["store"], their_product, "product_not_found"),
        (their_store, milk, "product_not_found"),
    ):
        problem = other.post(
            "/api/v1/forecast-previews",
            {"store_id": store, "product_ids": [product], "origin_date": ORIGIN.isoformat()},
            expect=404,
        )
        assert problem["code"] in {"store_not_found", code}
    own = other.post(
        "/api/v1/forecast-previews",
        {
            "store_id": their_store,
            "product_ids": [their_product],
            "origin_date": ORIGIN.isoformat(),
        },
        expect=200,
    )
    assert own["series"][0]["reason_code"] == "cold_start"  # nothing of the first tenant leaks in
    assert own["series"][0]["provenance"]["input_batch_ids"] == []


def test_a_viewer_may_preview_because_it_changes_nothing(
    api: Api, shop: dict[str, str], client: TestClient, clock: FixedClock, tenant_id: UUID
) -> None:
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    viewer = Api(client, clock, tenant_id, roles=(Role.VIEWER,))
    body = viewer.post(
        "/api/v1/forecast-previews",
        {"store_id": shop["store"], "product_ids": [milk], "origin_date": ORIGIN.isoformat()},
        expect=200,
    )
    assert body["series"][0]["outcome"] == "produced"


@pytest.mark.invariant("I-D19")
def test_a_demonstration_tenant_is_labelled(
    client: TestClient, clock: FixedClock, app_engine: Engine
) -> None:
    demo = Api(
        client,
        clock,
        create_tenant(
            app_engine, "Synthetic demo", FixedClock(T0), data_origin=DataOrigin.DEMONSTRATION
        ),
    )
    store, product = demo.store(), demo.product("DEMO-SKU")
    body = demo.post(
        "/api/v1/forecast-previews",
        {"store_id": store, "product_ids": [product], "origin_date": ORIGIN.isoformat()},
        expect=200,
    )
    assert body["data_origin"] == "demonstration"


# ---------------------------------------------------------------- nothing is written
TABLES = (
    "ingestion.import_batch",
    "ingestion.raw_row",
    "ingestion.sales_observation",
    "ingestion.inventory_snapshot",
    "ingestion.coverage_record",
    "ingestion.batch_retraction",
    "ingestion.validation_run",
    "ingestion.source_file",
    "catalog.product",
    "catalog.store",
    "ledger.entry",
    "recommendation.recommendation",
)


def row_counts(engine: Engine, tenant: UUID) -> dict[str, int]:
    with engine.connect() as conn, conn.begin():
        set_tenant(conn, tenant)
        return {
            table: int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
            for table in TABLES
        }


@pytest.mark.invariant("I-F22")
def test_a_preview_writes_no_rows_anywhere(
    api: Api, shop: dict[str, str], app_engine: Engine, tenant_id: UUID
) -> None:
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    before = row_counts(app_engine, tenant_id)
    assert before["ingestion.sales_observation"] == DAYS
    for _ in range(3):
        preview(api, shop, [milk], compare={"origins": 3})
    assert row_counts(app_engine, tenant_id) == before


# ---------------------------------------------------------------- validation and the origin rule
@pytest.mark.parametrize(
    ("extra", "status", "code"),
    [
        ({"horizon_days": 0}, 422, "invalid_horizon"),
        ({"horizon_days": 29}, 422, "invalid_horizon"),
        ({"compare": {"origins": 9}}, 422, "invalid_comparison"),
        ({"compare": {"origins": -1}}, 422, "invalid_comparison"),
        ({"compare": {"origins": 2, "spacing_days": 0}}, 422, "invalid_comparison"),
        ({"compare": {"origins": 8, "spacing_days": 28}}, 422, "preview_range_too_long"),
        ({"seed": -1}, 422, "invalid_seed"),
        ({"history_days": 0}, 422, "invalid_history_days"),
        ({"origin_date": "2026-03-02"}, 422, "origin_not_completed"),
        ({"origin_date": "2026-04-01"}, 422, "origin_not_completed"),
        ({"as_of": "2030-01-01T00:00:00+00:00"}, 422, "as_of_in_future"),
        ({"as_of": "2026-03-01T10:00:00"}, 422, "invalid_as_of"),
    ],
)
@pytest.mark.invariant("I-F16")
def test_invalid_requests_are_refused_with_a_stable_code(
    api: Api, shop: dict[str, str], extra: dict[str, Any], status: int, code: str
) -> None:
    milk = new_product(api, "MILK")
    problem = preview(api, shop, [milk], expect=status, **extra)
    assert problem["code"] == code


def test_comparison_work_is_capped_by_products_times_origins(
    api: Api, shop: dict[str, str]
) -> None:
    ids = [new_product(api, f"CAP-{i}") for i in range(11)]
    too_big = preview(api, shop, ids, compare={"origins": 8}, expect=422)
    assert too_big["code"] == "preview_comparison_too_large"
    assert "at most 80" in too_big["detail"]
    ten = ids[:10]
    assert preview(api, shop, ten, compare={"origins": 8})["compare"]["origins"] == 8
    assert preview(api, shop, ids, compare={"origins": 0})["comparison"] is None


def test_product_list_rules(api: Api, shop: dict[str, str]) -> None:
    milk = new_product(api, "MILK")
    assert preview(api, shop, [], expect=422)["code"] == "invalid_product_list"
    many = [str(uuid4()) for _ in range(21)]
    assert preview(api, shop, many, expect=422)["code"] == "invalid_product_list"
    assert preview(api, shop, [milk, milk], expect=422)["code"] == "duplicate_product"
    assert preview(api, shop, [milk, str(uuid4())], expect=404)["code"] == "product_not_found"
    assert preview(api, shop, [milk], store=str(uuid4()), expect=404)["code"] == "store_not_found"


def test_unknown_fields_and_policies_are_rejected(api: Api, shop: dict[str, str]) -> None:
    milk = new_product(api, "MILK")
    preview(api, shop, [milk], expect=422, surprise=True)
    refused = preview(api, shop, [milk], expect=422, policy="slice_v0")  # not the active one
    assert refused["code"] == "unknown_policy"


@pytest.mark.invariant("I-F16")
def test_the_origin_rule_follows_the_store_timezone(
    api: Api, shop: dict[str, str], clock: FixedClock
) -> None:
    """At 23:30 UTC it is already tomorrow in Lagos (UTC+1), so 'today' is no longer open."""
    milk = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    clock.advance(timedelta(hours=14))  # 2026-03-02 23:30 UTC = 2026-03-03 00:30 in Lagos
    assert preview(api, shop, [milk], origin="2026-03-02", compare={"origins": 0})["status"]
    assert (
        preview(api, shop, [milk], origin="2026-03-03", expect=422)["code"]
        == "origin_not_completed"
    )
