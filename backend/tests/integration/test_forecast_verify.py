"""Replay of stored forecast runs and the read API for runs (oracle-forecasting task 20).

SYNTHETIC data only. ``verify`` recomputes a stored run at its stored knowledge time and
compares it with what was stored (design 7.4, R13.6). It writes nothing.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from memreda.application.common import Invalid
from memreda.application.forecasting import ForecastingService, PreviewView, RunRequest
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.errors import PermissionDenied
from memreda.core.identity import Actor, Role
from memreda.core.runmeta import RunMetadata
from memreda.forecasting.api import RELATIVE_TOLERANCE, ReplayResult, RunRecord
from tests.factories import actor
from tests.integration import test_forecast_runs
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api
from tests.integration.test_forecast_preview import ingest, sales_rows
from tests.integration.test_forecast_runs import (
    analyst,
    count,
    http_run,
    request,
    service,
)

pytestmark = pytest.mark.invariant("I-D11")
shop = test_forecast_runs.shop  # the same synthetic store and products as task 19


def a_run(
    db_settings: Settings, engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> RunRecord:
    return (
        service(db_settings, engine, clock).create_run(analyst(shop["tenant"]), request(shop)).run
    )


def test_a_stored_run_replays_as_a_match_and_verify_writes_nothing(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    stored = a_run(db_settings, app_engine, clock, shop)
    before = count(app_engine, shop["tenant"])
    clock.advance(timedelta(hours=2))
    outcome = service(db_settings, app_engine, clock).verify_run(analyst(shop["tenant"]), stored.id)
    assert outcome.verdict.result is ReplayResult.MATCH
    assert outcome.verdict.first_difference is None
    assert outcome.verdict.series_compared == len(stored.series)
    assert outcome.as_of == stored.as_of
    assert count(app_engine, shop["tenant"]) == before


def test_a_run_still_matches_after_later_imports_change_the_data(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, api: Api, shop: dict[str, Any]
) -> None:
    """The replay reads at the stored ``as_of``: data committed later is invisible (I-D11)."""
    stored = a_run(db_settings, app_engine, clock, shop)
    ingest(api, shop, sales_rows("NEVER-SOLD"))  # the unsold product now has history
    clock.advance(timedelta(seconds=1))
    svc = service(db_settings, app_engine, clock)
    fresh = svc.create_run(analyst(shop["tenant"]), request(shop))  # not vacuous: data changed
    assert fresh.run.content_sha256 != stored.content_sha256
    assert svc.verify_run(analyst(shop["tenant"]), stored.id).verdict.result is ReplayResult.MATCH


class OtherPlatform(ForecastingService):
    """A simulated platform change: another fingerprint, and the recomputed first mean moved by
    half the tolerance, as a different numeric library might round it."""

    def _run_record(
        self, view: PreviewView, req: RunRequest, fingerprint: str, who: Actor
    ) -> RunRecord:
        record = super()._run_record(view, req, fingerprint, who)
        rows = list(record.series)
        first = next(i for i, s in enumerate(rows) if s.points)
        s = rows[first]
        point = s.points[0]
        nudged = point.mean_base_qty * (1 + RELATIVE_TOLERANCE / 2)
        rows[first] = replace(
            s, points=(replace(point, mean_base_qty=nudged), *s.points[1:]), output_sha256="9" * 64
        )
        return replace(record, series=tuple(rows))


def other_platform(db_settings: Settings, engine: Engine, clock: FixedClock) -> ForecastingService:
    from memreda.app import forecasting_unit_of_work

    meta = RunMetadata(
        code_version="unknown",
        lock_sha256="unknown",
        platform={"python": "3.99", "numpy": "9.9", "scipy": "9.9"},
        flags=("code_version_unknown", "lock_hash_unknown"),
    )
    return OtherPlatform(forecasting_unit_of_work(db_settings, engine), clock, meta)


def test_a_platform_change_within_tolerance_matches_within_tolerance(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    stored = a_run(db_settings, app_engine, clock, shop)
    verdict = (
        other_platform(db_settings, app_engine, clock)
        .verify_run(analyst(shop["tenant"]), stored.id)
        .verdict
    )
    assert verdict.result is ReplayResult.MATCH_WITHIN_TOLERANCE
    assert verdict.platform_differs


def test_a_stored_value_altered_by_the_schema_owner_is_a_mismatch(
    db_settings: Settings,
    app_engine: Engine,
    migrator_engine: Engine,
    clock: FixedClock,
    shop: dict[str, Any],
) -> None:
    """Only the migration role can change a stored row, and only by disabling the append-only
    trigger. The stored output hashes are left as they were; verify still finds the change."""
    stored = a_run(db_settings, app_engine, clock, shop)
    target = next(s for s in stored.series if s.points)
    with migrator_engine.begin() as conn:
        set_tenant(conn, shop["tenant"])
        conn.execute(text("ALTER TABLE forecasting.forecast_point DISABLE TRIGGER append_only_row"))
        changed = conn.execute(
            text(
                "UPDATE forecasting.forecast_point SET mean_base_qty = mean_base_qty + 1 "
                "WHERE forecast_id = :id AND horizon_step = 1"
            ),
            {"id": target.id},
        ).rowcount
        conn.execute(text("ALTER TABLE forecasting.forecast_point ENABLE TRIGGER append_only_row"))
    assert changed == 1
    verdict = (
        service(db_settings, app_engine, clock)
        .verify_run(analyst(shop["tenant"]), stored.id)
        .verdict
    )
    assert verdict.result is ReplayResult.MISMATCH
    assert verdict.first_difference is not None
    assert verdict.first_difference.field == "run_sha256"


def test_verify_needs_the_analyst_or_admin_role_and_an_existing_run(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    stored = a_run(db_settings, app_engine, clock, shop)
    svc = service(db_settings, app_engine, clock)
    for role in (Role.VIEWER, Role.APPROVER):
        who = actor(tenant_id=shop["tenant"], roles=(role,), subject="someone@synthetic.test")
        with pytest.raises(PermissionDenied):
            svc.verify_run(who, stored.id)
    admin = actor(tenant_id=shop["tenant"], roles=(Role.ADMIN,), subject="admin@synthetic.test")
    assert svc.verify_run(admin, stored.id).verdict.result is ReplayResult.MATCH
    from memreda.application.common import NotFound

    with pytest.raises(NotFound):
        svc.verify_run(analyst(shop["tenant"]), uuid4())


def rule_v1_service(db_settings: Settings, engine: Engine, clock: FixedClock) -> ForecastingService:
    """Configured as the application wires it since task 20a."""
    from memreda.forecasting.api import RULE_V1, ModelConfig

    return service(
        db_settings,
        engine,
        clock,
        policy=RULE_V1,
        model_config=ModelConfig(windows=False),
        windows_off_reason="deferred_performance",
    )


@pytest.mark.invariant("I-F22")
def test_a_rule_v1_run_equals_its_preview_and_replays_as_a_match(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    svc = rule_v1_service(db_settings, app_engine, clock)
    who = analyst(shop["tenant"])
    run = svc.create_run(who, request(shop)).run
    assert (run.policy_id, run.config["policy"]["policy_id"]) == ("rule_v1", "rule_v1")
    assert run.config["model"]["windows"] is False
    produced = [s for s in run.series if s.outcome == "produced"]
    assert produced
    assert all(s.windows == () for s in produced)
    assert {s.windows_unavailable_reason for s in produced} == {"deferred_performance"}
    from memreda.application.forecasting import PreviewRequest

    preview = svc.preview(who, PreviewRequest(
        store_id=UUID(shop["store"]), product_ids=tuple(shop["products"]),
        origin_date=run.origin_date, horizon_days=run.horizon_days, as_of=run.as_of,
        compare_origins=0))  # fmt: skip
    assert preview.windows_unavailable_reason == "deferred_performance"
    assert preview.content_sha256 == run.content_sha256
    assert svc.verify_run(who, run.id).verdict.result is ReplayResult.MATCH


def test_a_run_of_an_earlier_policy_replays_with_its_own_policy_and_configuration(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    """A slice_v0 run stored before the switch stays verifiable on a rule_v1 server: replay
    rebuilds the policy and configuration from the run's config document."""
    old = a_run(db_settings, app_engine, clock, shop)  # slice_v0, windows on
    assert old.policy_id == "slice_v0"
    verdict = (
        rule_v1_service(db_settings, app_engine, clock)
        .verify_run(analyst(shop["tenant"]), old.id)
        .verdict
    )
    assert verdict.result is ReplayResult.MATCH


def test_a_run_whose_models_this_server_lacks_is_refused_not_replayed_differently(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    from memreda.forecasting.api import default_registry

    stored = a_run(db_settings, app_engine, clock, shop)  # slice_v0 uses seasonal_naive
    reduced = {k: v for k, v in default_registry().items() if k != "seasonal_naive"}
    svc = service(db_settings, app_engine, clock, registry=reduced)
    with pytest.raises(Invalid) as caught:
        svc.verify_run(analyst(shop["tenant"]), stored.id)
    assert caught.value.code == "policy_unavailable"


# ---------------------------------------------------------------- HTTP


def viewer_api(api: Api) -> Api:
    return Api(api.client, api.clock, api.tenant_id, roles=(Role.VIEWER,))


def test_http_reads_list_get_series_and_latest(api: Api, shop: dict[str, Any]) -> None:
    first = http_run(api, shop, uuid4())
    second = http_run(api, shop, uuid4(), horizon_days=5)
    reader = viewer_api(api)
    page = reader.get("/api/v1/forecast-runs", params={"store_id": shop["store"], "limit": 1})
    assert [r["run_id"] for r in page["items"]] == [second["run_id"]]  # newest first
    assert page["items"][0]["value_kind"] == "estimated"
    rest = reader.get("/api/v1/forecast-runs", params={"store_id": shop["store"],
                                                       "cursor": page["next_cursor"]})  # fmt: skip
    assert first["run_id"] in [r["run_id"] for r in rest["items"]]
    bad = reader.get("/api/v1/forecast-runs", params={"cursor": "not-a-cursor"}, expect=422)
    assert bad["code"] == "invalid_cursor"

    detail = reader.get(f"/api/v1/forecast-runs/{first['run_id']}")
    assert detail["run_sha256"] == first["run_sha256"]
    assert len(detail["series"]) == 5  # 3 primaries + 2 baselines
    not_produced = reader.get(f"/api/v1/forecast-runs/{first['run_id']}/series",
                              params={"outcome": "not_produced"})  # fmt: skip
    assert [s["product_id"] for s in not_produced] == [str(shop["products"][2])]
    assert not_produced[0]["reason_text"]

    produced = next(s for s in detail["series"] if s["outcome"] == "produced")
    full = reader.get(f"/api/v1/forecast-series/{produced['forecast_id']}")
    assert full["value_kind"] == "estimated"
    assert full["run"]["run_id"] == first["run_id"]
    assert len(full["forecast"]) == 7
    assert full["input_batch_ids"]

    milk = {"store_id": shop["store"], "product_id": str(shop["products"][0])}
    latest = reader.get("/api/v1/forecasts/latest", params=milk)
    assert latest["primary"]["run"]["run_id"] == second["run_id"]  # same origin, newer run
    assert latest["baseline"]["role"] == "baseline"
    never = {"store_id": shop["store"], "product_id": str(shop["products"][2])}
    missing = reader.get("/api/v1/forecasts/latest", expect=404, params=never)
    assert missing["code"] == "forecast_not_found"


@pytest.mark.invariant("I-F5")
def test_no_response_has_a_point_forecast_without_its_quantiles(
    api: Api, shop: dict[str, Any]
) -> None:
    run = http_run(api, shop, uuid4())
    detail = api.get(f"/api/v1/forecast-runs/{run['run_id']}")
    days: list[dict[str, Any]] = []
    for s in detail["series"]:
        days += api.get(f"/api/v1/forecast-series/{s['forecast_id']}")["forecast"]
    milk = {"store_id": shop["store"], "product_id": str(shop["products"][0])}
    latest = api.get("/api/v1/forecasts/latest", params=milk)
    days += latest["primary"]["forecast"] + latest["baseline"]["forecast"]
    assert days
    levels = ["0.01", "0.05", "0.10", "0.25", "0.50", "0.75", "0.90", "0.95", "0.99"]
    for day in days:
        assert list(day["quantiles"]) == levels
        assert day["median_base_qty"] == day["quantiles"]["0.50"]
        values = [Decimal(day["quantiles"][k]) for k in levels]
        assert values == sorted(values)  # I-F2
        assert values[0] >= 0  # I-F3


def test_http_verify_and_the_role_matrix(api: Api, shop: dict[str, Any]) -> None:
    run = http_run(api, shop, uuid4())
    out = api.post(f"/api/v1/forecast-runs/{run['run_id']}/verify", expect=200)
    assert out["result"] == "match"
    assert out["relative_tolerance"] == "0.000001"
    assert out["first_difference"] is None
    reader = viewer_api(api)
    body = {"client_request_id": str(uuid4()), "store_id": shop["store"],
            "product_ids": [str(shop["products"][0])], "origin_date": run["origin_date"],
            "horizon_days": 7}  # fmt: skip
    for url, payload in ((f"/api/v1/forecast-runs/{run['run_id']}/verify", None),
                         ("/api/v1/forecast-runs", body)):  # fmt: skip
        refused = reader.call("POST", url, json=payload, expect=403)
        assert refused.json()["code"] == "insufficient_role"
    for url in (
        "/api/v1/forecast-runs",
        f"/api/v1/forecast-runs/{run['run_id']}",
        f"/api/v1/forecast-runs/{run['run_id']}/series",
    ):
        reader.get(url)
    assert (
        api.post(f"/api/v1/forecast-runs/{uuid4()}/verify", expect=404)["code"]
        == "forecast_run_not_found"
    )
    anonymous = api.client.get("/api/v1/forecast-runs")
    assert anonymous.status_code == 401


def test_runs_of_another_tenant_are_invisible(
    api: Api, app_engine: Engine, shop: dict[str, Any]
) -> None:
    from memreda.core.tenants import create_tenant
    from tests.factories import T0

    run = http_run(api, shop, uuid4())
    other = Api(api.client, api.clock, create_tenant(app_engine, "Other synthetic", FixedClock(T0)))
    assert other.get("/api/v1/forecast-runs")["items"] == []
    forecast_id = api.get(f"/api/v1/forecast-runs/{run['run_id']}")["series"][0]["forecast_id"]
    api.get(f"/api/v1/forecast-series/{forecast_id}")  # visible to its own tenant
    hidden = other.get(f"/api/v1/forecast-series/{forecast_id}", expect=404)
    assert hidden["code"] == "forecast_series_not_found"
    assert other.get(f"/api/v1/forecast-runs/{run['run_id']}", expect=404)["code"] == (
        "forecast_run_not_found"
    )
    other.post(f"/api/v1/forecast-runs/{run['run_id']}/verify", expect=404)
    milk = {"store_id": shop["store"], "product_id": str(shop["products"][0])}
    other.get("/api/v1/forecasts/latest", params=milk, expect=404)


def test_http_previews_and_runs_use_rule_v1_and_refuse_another_policy(
    api: Api, shop: dict[str, Any]
) -> None:
    body = {"store_id": shop["store"], "product_ids": [str(p) for p in shop["products"]],
            "origin_date": "2026-03-01", "horizon_days": 7, "compare": {"origins": 0}}  # fmt: skip
    preview = api.post("/api/v1/forecast-previews", body, expect=200)
    assert preview["policy"]["policy_id"] == "rule_v1"
    produced = [s for s in preview["series"] if s["outcome"] == "produced"]
    assert produced
    for s in produced:
        assert s["primary"]["windows"] == []
        assert s["primary"]["windows_unavailable_reason"] == "deferred_performance"
    refused = api.post("/api/v1/forecast-previews", body | {"policy": "slice_v0"}, expect=422)
    assert refused["code"] == "unknown_policy"
    run = http_run(api, shop, uuid4())
    assert run["policy_id"] == "rule_v1"
