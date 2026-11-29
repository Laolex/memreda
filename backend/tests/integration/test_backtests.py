"""Backtests over HTTP (oracle-forecasting task 12; I-E1, I-E11, I-D11). Synthetic data only.

History here is loaded in one go at the test clock's time, as a retailer's first upload of old
exports would be. Class A can score it (optimistically); class B must refuse it.
Knowledge-time replay on progressively uploaded history is in ``test_backtests_replay.py``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from memreda.core.clock import FixedClock
from memreda.core.identity import Role
from memreda.core.tenants import create_tenant
from tests.factories import T0
from tests.fixtures.synthetic.builders import daily_profile, inventory_profile
from tests.integration.ingestion_support import Api
from tests.integration.test_forecast_preview import (
    FIRST,
    ORIGIN,
    between,
    day_offset,
    dmy,
    ingest,
    new_product,
    sales_rows,
)

URL = "/api/v1/backtests"
COMPARE_URL = "/api/v1/backtests/exposure-policy-comparison"


def backtest(
    api: Api, shop: dict[str, str], products: list[str], *, expect: int = 200, **extra: Any
) -> dict[str, Any]:
    body = {"store_id": shop["store"], "product_ids": products, "n_origins": 4, **extra}
    result = api.post(URL, body, expect=expect)
    assert isinstance(result, dict)
    return result


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    return {
        "store": api.store(),
        "daily": api.profile(daily_profile(), "pos-daily"),
        "stock": api.profile(inventory_profile(), "stock-count"),
    }


@pytest.fixture
def milk(api: Api, shop: dict[str, str]) -> str:
    product = new_product(api, "MILK")
    ingest(api, shop, sales_rows("MILK"))
    return product


@pytest.mark.invariant("I-E1")
def test_class_a_scores_the_policy_and_is_labelled_optimistic(
    api: Api, shop: dict[str, str], milk: str
) -> None:
    bread = new_product(api, "BREAD")
    ingest(api, shop, sales_rows("BREAD", qty=lambda d: 3 + d.toordinal() % 4))
    body = backtest(api, shop, [milk, bread], n_origins=8)
    assert body["persisted"] is False
    assert body["value_kind"] == "estimated"
    assert body["evidence_class"] == "A_statistical_rolling_origin"
    assert body["optimistic"] is True
    assert body["notice"]["code"] == "L-E1"
    assert body["data_origin"] == "live"
    # the latest origin whose 14 targets are all observed, then weekly steps back
    assert body["origins"] == [day_offset(14 + 7 * k).isoformat() for k in range(7, -1, -1)]
    assert body["origins_excluded"] == {}
    assert body["origin_knowledge"] == []
    assert body["folds_requested"] == 2 * 8
    assert set(body["metrics"]) == set(body["models"])
    for block in body["metrics"].values():
        assert block["headline"]["withheld"] is False
        # every target day was observed; 224 reaches the 200 points needed to report a number
        assert block["headline"]["n_targets"] == 2 * 8 * 14
        assert block["counts"]["missing"] == 0
    assert body["pre_exposure_policy"] == "mask"


@pytest.mark.invariant("I-E11")
def test_class_b_on_history_loaded_at_once_is_refused_and_never_answered_with_class_a(
    api: Api, shop: dict[str, str], milk: str
) -> None:
    problem = backtest(api, shop, [milk], evidence_class="B", expect=422)
    assert problem["code"] == "knowledge_time_unreconstructable"
    assert problem["excluded_origins"] == {"knowledge_time_unreconstructable": 4}
    assert "metrics" not in problem
    assert "class A" in problem["detail"]  # says what can be asked for instead


@pytest.mark.invariant("I-D11")
@pytest.mark.invariant("I-E3")
def test_a_fixed_knowledge_time_ignores_late_batches_claims_and_retractions(
    api: Api, shop: dict[str, str]
) -> None:
    p = new_product(api, "P-LEAK")
    new_product(api, "Q-LEAK")  # the claiming batch needs a known product
    gap1 = between(30, 26)  # target days filled late by sales
    gap2 = between(20, 16)  # target days claimed late as zero
    base = ingest(api, shop, sales_rows("P-LEAK", skip=lambda d: gap1(d) or gap2(d)))
    known = base["batch"]["committed_at"]
    before = backtest(api, shop, [p], as_of=known)
    ingest(api, shop, sales_rows("P-LEAK", first=day_offset(30), last=day_offset(26)))
    claim = ingest(
        api,
        shop,
        [(dmy(day_offset(18)), "Q-LEAK", 3, "", "")],
        coverage=(day_offset(20).isoformat(), day_offset(16).isoformat()),
    )
    middle = backtest(api, shop, [p], as_of=claim["batch"]["committed_at"])
    api.post(
        f"/api/v1/import-batches/{base['batch']['id']}/retract",
        {"reason": "Synthetic: wrong file"},
        expect=200,
    )
    assert backtest(api, shop, [p], as_of=known) == before
    # Not vacuous: the missing target days were left out, never scored as zero (I-E3), and a
    # later knowledge time does score them.
    model = before["baseline_id"]
    n_before = before["metrics"][model]["headline"]["n_targets"]
    n_middle = middle["metrics"][model]["headline"]["n_targets"]
    assert n_middle == 4 * 14
    assert before["metrics"][model]["counts"]["missing"] == 17
    # Target days overlap across origins: the gaps hit 5 + 2 targets of the first two origins
    # (gap 1) and 5 + 5 of the middle two (gap 2).
    assert n_before == n_middle - 17


def test_the_exposure_policy_comparison_runs_both_policies_on_the_same_targets(
    api: Api, shop: dict[str, str]
) -> None:
    """A product launched mid-history after claimed zeros: mask drops the pre-launch zeros,
    keep trains on them. The answer is evidence for decision D-F2, not a recommendation."""
    new_product(api, "FILLER")
    late = [new_product(api, sku) for sku in ("LAUNCH", "LAUNCH-2", "LAUNCH-3")]
    ingest(api, shop, sales_rows("FILLER", last=day_offset(80)), coverage=(
        FIRST.isoformat(), day_offset(80).isoformat()))  # fmt: skip
    ingest(api, shop, sales_rows("LAUNCH", first=day_offset(79)))
    ingest(api, shop, sales_rows("LAUNCH-2", first=day_offset(79), qty=lambda d: 4))
    ingest(api, shop, sales_rows("LAUNCH-3", first=day_offset(79), qty=lambda d: 1 + d.day % 3))
    body = {"store_id": shop["store"], "product_ids": late, "n_origins": 8}
    result = api.post(COMPARE_URL, body, expect=200)
    assert result["persisted"] is False
    assert result["mask"]["pre_exposure_policy"] == "mask"
    assert result["keep"]["pre_exposure_policy"] == "keep"
    assert result["mask"]["origins"] == result["keep"]["origins"]
    assert result["mask"]["as_of"] == result["keep"]["as_of"]
    assert result["mask"]["config_sha256"] != result["keep"]["config_sha256"]
    assert set(result["keep_vs_mask"]) == set(result["mask"]["models"])

    # Masking leaves the three earliest origins (16-30 days after launch) too little history
    # for the naive models' empirical intervals, so they are unavailable there; keeping the
    # zeros scores them. The long-run mean is available either way. Comparisons use only the
    # targets both policies scored.
    def total(policy: str, model: str) -> int:
        count = result[policy]["metrics"][model]["counts"]["total"]
        assert isinstance(count, int)
        return count

    for model in ("naive", "seasonal_naive"):
        assert result["mask"]["availability"][model]["folds_scored"] == 3 * 5
        assert (total("mask", model), total("keep", model)) == (3 * 5 * 14, 3 * 8 * 14)
        assert result["keep_vs_mask"][model]["n_common_targets"] == 3 * 5 * 14
    assert (total("mask", "historical_mean"), total("keep", "historical_mean")) == (336, 336)
    assert result["mask"]["folds_rejected_by_data_gate"] == {}
    # Not vacuous: the long-run mean is pulled down by the kept pre-launch zeros.
    mean_mask = result["mask"]["metrics"]["historical_mean"]["headline"]
    mean_keep = result["keep"]["metrics"]["historical_mean"]["headline"]
    assert mean_keep["bias"]["value"] != mean_mask["bias"]["value"]
    assert result["keep_vs_mask"]["historical_mean"]["model_id"] == "historical_mean@keep"
    problem = api.post(COMPARE_URL, {**body, "pre_exposure_policy": "keep"}, expect=422)
    assert problem["code"] == "policy_not_allowed"


def test_a_viewer_may_not_run_a_backtest(
    api: Api, shop: dict[str, str], milk: str, client: TestClient, clock: FixedClock
) -> None:
    viewer = Api(client, clock, api.tenant_id, roles=(Role.VIEWER,))
    for url in (URL, COMPARE_URL):
        body = {"store_id": shop["store"], "product_ids": [milk]}
        assert viewer.post(url, body, expect=403)["code"] == "insufficient_role"


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ({"n_origins": 27}, "invalid_origins"),
        ({"horizon_days": 29}, "invalid_horizon"),
        ({"min_known_fraction": "0"}, "invalid_known_fraction"),
        ({"origin_lag_hours": 25}, "invalid_origin_lag"),
        ({"last_origin": ORIGIN.isoformat()}, "targets_in_future"),
    ],
)
def test_out_of_range_requests_are_refused(
    api: Api, shop: dict[str, str], milk: str, extra: dict[str, Any], code: str
) -> None:
    assert backtest(api, shop, [milk], expect=422, **extra)["code"] == code


def test_too_many_folds_are_refused_before_any_work(api: Api, shop: dict[str, str]) -> None:
    products = [str(UUID(int=i + 1)) for i in range(20)]  # validated before any lookup
    problem = backtest(api, shop, products, n_origins=21, expect=422)
    assert problem["code"] == "backtest_too_large"
    extra = api.post(URL, {"store_id": shop["store"], "product_ids": [], "x": 1}, expect=422)
    assert extra["code"] != "backtest_too_large"  # unknown fields are rejected by the schema


def test_another_tenants_ids_are_not_found(
    api: Api, shop: dict[str, str], milk: str, client: TestClient, clock: FixedClock,
    app_engine: Engine,
) -> None:  # fmt: skip
    other = Api(client, clock, create_tenant(app_engine, "Other synthetic tenant", FixedClock(T0)))
    problem = other.post(URL, {"store_id": shop["store"], "product_ids": [milk]}, expect=404)
    assert problem["code"] in {"store_not_found", "product_not_found"}
    their_store = other.store()
    problem = other.post(URL, {"store_id": their_store, "product_ids": [milk]}, expect=404)
    assert problem["code"] == "product_not_found"
