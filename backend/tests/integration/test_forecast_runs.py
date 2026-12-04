"""Stored forecast runs from the preview pipeline (oracle-forecasting task 19). Synthetic data.

Request identity (``request_sha256``) and run integrity (``run_sha256``) are separate: the first
decides whether two submissions are the same request; the second covers what was stored.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from memreda.app import forecasting_unit_of_work
from memreda.application.forecasting import (
    ClientRequestMismatch,
    ForecastingService,
    PreviewRequest,
    RunRequest,
)
from memreda.core.canonical import canonical_json, sha256_hex
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.errors import PermissionDenied
from memreda.core.identity import Actor, Role
from memreda.core.runmeta import collect_run_metadata
from memreda.core.tenants import create_tenant
from memreda.forecasting.api import AttemptStatus, RunRecord, run_sha256
from tests.factories import T0, actor
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api
from tests.integration.test_forecast_preview import ORIGIN, ingest, new_product, sales_rows

TABLES = ("forecast_run", "forecast_series", "forecast_point", "forecast_window")


@pytest.fixture
def shop(api: Api) -> dict[str, Any]:
    from tests.fixtures.synthetic.builders import daily_profile, inventory_profile

    store = api.store()
    shop = {"store": store, "daily": api.profile(daily_profile(), "pos-daily"),
            "stock": api.profile(inventory_profile(), "stock-count")}  # fmt: skip
    milk, bread, empty = (new_product(api, sku) for sku in ("MILK", "BREAD", "NEVER-SOLD"))
    ingest(api, shop, sales_rows("MILK") + sales_rows("BREAD", qty=lambda d: 3 + d.day % 4))
    api.clock.advance(timedelta(seconds=1))  # a run reads strictly before now (I-D11)
    return shop | {"products": [UUID(milk), UUID(bread), UUID(empty)], "tenant": api.tenant_id}


def service(
    db_settings: Settings, engine: Engine, clock: FixedClock, **kw: Any
) -> ForecastingService:
    uow = kw.pop("uow", None) or forecasting_unit_of_work(db_settings, engine)
    return ForecastingService(uow, clock, collect_run_metadata({}), **kw)


def analyst(tenant: UUID) -> Actor:
    return actor(tenant_id=tenant, roles=(Role.ANALYST,), subject="analyst@synthetic.test")


def request(shop: dict[str, Any], key: UUID | None = None, **kw: Any) -> RunRequest:
    return RunRequest(client_request_id=key or uuid4(), store_id=UUID(shop["store"]),
                      product_ids=tuple(shop["products"]), origin_date=ORIGIN, horizon_days=7,
                      **kw)  # fmt: skip


def count(engine: Engine, tenant: UUID) -> dict[str, int]:
    with engine.connect() as conn, conn.begin():
        set_tenant(conn, tenant)
        return {
            t: conn.execute(text(f"SELECT count(*) FROM forecasting.{t}")).scalar_one()
            for t in TABLES
        }


def stored(db_settings: Settings, engine: Engine, tenant: UUID, run_id: UUID) -> RunRecord | None:
    with forecasting_unit_of_work(db_settings, engine).transaction(tenant) as tx:
        return tx.forecast_runs.get_run(run_id)


@pytest.mark.invariant("I-F22")
@pytest.mark.invariant("I-F18")
def test_a_run_is_stored_whole_and_matches_the_preview_of_the_same_request(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    svc = service(db_settings, app_engine, clock)
    who = analyst(shop["tenant"])
    outcome = svc.create_run(who, request(shop))
    assert outcome.created
    run = outcome.run
    assert stored(db_settings, app_engine, shop["tenant"], run.id) == run
    # integrity: the hash recomputes from what was read back; config is the hashed document
    assert run_sha256(run) == run.run_sha256
    assert sha256_hex(canonical_json(run.config)) == run.config_sha256
    assert (run.policy_id, run.config["policy"]["policy_id"]) == ("slice_v0", "slice_v0")
    # preview equivalence (I-F22): same content hash at the run's knowledge time
    preview = svc.preview(who, PreviewRequest(
        store_id=UUID(shop["store"]), product_ids=tuple(shop["products"]), origin_date=ORIGIN,
        horizon_days=7, as_of=run.as_of, compare_origins=0))  # fmt: skip
    assert preview.content_sha256 == run.content_sha256
    # every requested product once, in order; the unsold one is a gate refusal, not a model one
    primaries = [s for s in run.series if s.role == "primary"]
    assert [s.product_id for s in primaries] == shop["products"]
    milk, _bread, never = primaries
    assert milk.outcome == "produced"
    assert len(milk.points) == 7
    assert [e.model_id for e in milk.fallback_chain] == ["seasonal_naive", "historical_mean"]
    assert never.outcome == "not_produced"
    assert never.reason_code == "cold_start"
    assert {e.status for e in never.fallback_chain} == {AttemptStatus.NOT_EVALUATED}
    baselines = [s for s in run.series if s.role == "baseline"]
    assert [s.product_id for s in baselines] == shop["products"][:2]
    assert all([e.model_id for e in b.fallback_chain] == ["historical_mean", "naive"]
               for b in baselines)  # fmt: skip
    assert all(s.windows_unavailable_reason == "no_joint_distribution"
               for s in run.series if s.outcome == "produced")  # fmt: skip
    assert run.status == "completed_with_failures"


def test_the_same_key_and_body_returns_the_stored_run_without_computing(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    first = service(db_settings, app_engine, clock).create_run(
        analyst(shop["tenant"]), req := request(shop)
    )
    clock.advance(timedelta(hours=1))

    class Exploding:
        """Every model call fails the test: a retry must not compute anything."""

        def __init__(self, model_id: str) -> None:
            self.model_id, self.version = model_id, "1"

        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"a retry called {self.model_id}.{name}")

    from memreda.forecasting.api import default_registry

    exploding = {m: Exploding(m) for m in default_registry()}
    retry = service(db_settings, app_engine, clock, registry=exploding).create_run(
        analyst(shop["tenant"]), req
    )
    assert not retry.created
    assert retry.run == first.run
    assert count(app_engine, shop["tenant"])["forecast_run"] == 1


def test_the_same_key_with_another_body_is_a_409_and_stores_nothing(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    svc = service(db_settings, app_engine, clock)
    first = svc.create_run(analyst(shop["tenant"]), req := request(shop))
    for other in (replace(req, seed=1), replace(req, horizon_days=8),
                  replace(req, product_ids=req.product_ids[::-1]),
                  replace(req, as_of=first.run.as_of)):  # fmt: skip
        with pytest.raises(ClientRequestMismatch) as caught:
            svc.create_run(analyst(shop["tenant"]), other)
        assert caught.value.status == 409
        assert caught.value.code == "client_request_mismatch"
    assert count(app_engine, shop["tenant"])["forecast_run"] == 1


def test_the_same_key_in_another_tenant_is_an_independent_request(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, api: Api, shop: dict[str, Any]
) -> None:
    from tests.fixtures.synthetic.builders import daily_profile

    other_tenant = create_tenant(app_engine, "Other synthetic tenant", FixedClock(T0))
    other = Api(api.client, clock, other_tenant)
    other_shop = {"store": other.store(), "daily": other.profile(daily_profile(), "pos-daily")}
    product = UUID(new_product(other, "MILK"))
    ingest(other, other_shop, sales_rows("MILK"))
    key = uuid4()
    svc = service(db_settings, app_engine, clock)
    mine = svc.create_run(analyst(shop["tenant"]), request(shop, key))
    theirs = svc.create_run(analyst(other_tenant), RunRequest(
        client_request_id=key, store_id=UUID(other_shop["store"]), product_ids=(product,),
        origin_date=ORIGIN, horizon_days=7))  # fmt: skip
    assert mine.created
    assert theirs.created
    assert mine.run.id != theirs.run.id
    assert mine.run.request_sha256 != theirs.run.request_sha256  # tenant is in the fingerprint


class Racing(ForecastingService):
    """Both submissions finish computing before either writes, so they race on the insert
    itself (not on the initial lookup)."""

    def __init__(self, *args: Any, barrier: threading.Barrier, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self._barrier = barrier

    def _compute(self, actor: Actor, request: PreviewRequest) -> Any:
        view = super()._compute(actor, request)
        self._barrier.wait(timeout=120)
        return view


def race(db_settings: Settings, engine: Engine, clock: FixedClock, tenant: UUID,
         requests: list[RunRequest]) -> list[Any]:  # fmt: skip
    barrier = threading.Barrier(len(requests))
    results: list[Any] = [None] * len(requests)

    def submit(i: int) -> None:
        svc = Racing(forecasting_unit_of_work(db_settings, engine), clock,
                     collect_run_metadata({}), barrier=barrier)  # fmt: skip
        try:
            results[i] = svc.create_run(analyst(tenant), requests[i])
        except Exception as exc:  # the outcome under test
            results[i] = exc

    threads = [threading.Thread(target=submit, args=(i,)) for i in range(len(requests))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=300)
    return results


def test_two_concurrent_submissions_of_one_request_store_one_run_and_both_get_it(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    req = request(shop)
    results = race(db_settings, app_engine, clock, shop["tenant"], [req, req])
    assert all(not isinstance(r, Exception) for r in results), results
    assert sorted(r.created for r in results) == [False, True]
    assert results[0].run == results[1].run
    assert count(app_engine, shop["tenant"])["forecast_run"] == 1


def test_concurrent_submissions_of_one_key_with_different_bodies_keep_the_winner_only(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    req = request(shop)
    results = race(db_settings, app_engine, clock, shop["tenant"], [req, replace(req, seed=9)])
    created = [r for r in results if not isinstance(r, Exception)]
    refused = [r for r in results if isinstance(r, Exception)]
    assert len(created) == 1
    assert created[0].created
    assert len(refused) == 1
    assert isinstance(refused[0], ClientRequestMismatch), refused  # not the winner's run
    assert count(app_engine, shop["tenant"])["forecast_run"] == 1


def test_a_retry_after_the_data_changed_returns_the_original_run(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, api: Api, shop: dict[str, Any]
) -> None:
    svc = service(db_settings, app_engine, clock)
    first = svc.create_run(analyst(shop["tenant"]), req := request(shop))
    ingest(api, shop, sales_rows("NEVER-SOLD"))  # the unsold product now has history
    clock.advance(timedelta(seconds=1))
    retry = svc.create_run(analyst(shop["tenant"]), req)
    assert not retry.created
    assert retry.run == first.run
    fresh = svc.create_run(analyst(shop["tenant"]), request(shop))  # a new key: new request
    assert fresh.run.content_sha256 != first.run.content_sha256  # not vacuous: data did change
    assert [s.outcome for s in fresh.run.series if s.role == "primary"][2] == "produced"


class BoomAfterWrite:
    """Writes every row, then fails before commit: nothing may remain."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @contextmanager
    def transaction(self, tenant: UUID) -> Iterator[Any]:
        with self._inner.transaction(tenant) as ports:
            yield replace(ports, forecast_runs=_Boom(ports.forecast_runs))


class _Boom:
    def __init__(self, repo: Any) -> None:
        self._repo = repo

    def find_run_by_client_request(self, key: UUID) -> Any:
        return self._repo.find_run_by_client_request(key)

    def insert_run(self, run: RunRecord) -> None:
        self._repo.insert_run(run)
        raise RuntimeError("injected failure after every row was written")


def test_a_failure_during_persistence_leaves_no_row_and_the_key_free(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    uow = BoomAfterWrite(forecasting_unit_of_work(db_settings, app_engine))
    req = request(shop)
    with pytest.raises(RuntimeError, match="injected failure"):
        service(db_settings, app_engine, clock, uow=uow).create_run(analyst(shop["tenant"]), req)
    assert count(app_engine, shop["tenant"]) == dict.fromkeys(TABLES, 0)
    again = service(db_settings, app_engine, clock).create_run(analyst(shop["tenant"]), req)
    assert again.created


def test_a_viewer_cannot_store_runs_and_only_the_service_policy_can_be_requested(
    db_settings: Settings, app_engine: Engine, clock: FixedClock, shop: dict[str, Any]
) -> None:
    svc = service(db_settings, app_engine, clock)
    viewer = actor(tenant_id=shop["tenant"], roles=(Role.VIEWER,), subject="viewer@synthetic.test")
    with pytest.raises(PermissionDenied):
        svc.create_run(viewer, request(shop))
    from memreda.application.common import Invalid

    with pytest.raises(Invalid) as caught:
        svc.create_run(analyst(shop["tenant"]), request(shop, policy_id="rule_v1"))
    assert caught.value.code == "unknown_policy"
    assert count(app_engine, shop["tenant"])["forecast_run"] == 0


# ---------------------------------------------------------------- HTTP layer


def http_run(
    api: Api,
    shop: dict[str, Any],
    key: UUID,
    *,
    products: list[str] | None = None,
    origin: str = ORIGIN.isoformat(),
    horizon_days: int = 7,
    expect: int = 201,
) -> dict[str, Any]:
    product_ids = [str(p) for p in shop["products"]] if products is None else products
    body = {
        "client_request_id": str(key),
        "store_id": shop["store"],
        "product_ids": product_ids,
        "origin_date": origin,
        "horizon_days": horizon_days,
    }
    return cast(dict[str, Any], api.post("/api/v1/forecast-runs", body, expect=expect))


def test_http_create_run_stores_and_returns_shape(api: Api, shop: dict[str, Any]) -> None:
    key = uuid4()
    out = http_run(api, shop, key)
    assert out["created"] is True
    assert out["status"] == "completed_with_failures"  # NEVER-SOLD has no demand
    assert out["run_id"] is not None
    assert out["run_sha256"] != "0" * 64
    assert out["request_sha256"] is not None
    assert out["content_sha256"] is not None
    assert out["config_sha256"] is not None
    assert out["data_origin"] == "live"
    assert out["series_requested"] == 3
    assert out["series_produced"] == 2  # MILK and BREAD have data; NEVER-SOLD does not
    roles = {s["role"] for s in out["series"]}
    assert roles == {"primary", "baseline"}
    primary = next(s for s in out["series"] if s["role"] == "primary")
    assert primary["points"] == 7  # one per horizon day
    assert primary["model_id"] is not None
    # NEVER-SOLD series is not_produced with a reason code
    never_sold = next(s for s in out["series"] if s["product_id"] == str(shop["products"][2]))
    assert never_sold["outcome"] == "not_produced"
    assert never_sold["reason_code"] is not None


def test_http_run_is_idempotent(api: Api, shop: dict[str, Any]) -> None:
    key = uuid4()
    first = http_run(api, shop, key)
    assert first["created"] is True
    again = http_run(api, shop, key, expect=200)  # 200: the run stored earlier, not a new one
    assert again["created"] is False
    assert again["run_id"] == first["run_id"]
    assert again["run_sha256"] == first["run_sha256"]


def test_http_client_request_mismatch_is_409(api: Api, shop: dict[str, Any]) -> None:
    key = uuid4()
    http_run(api, shop, key)
    # Same key, different product list: 409
    conflict = http_run(api, shop, key, products=[str(shop["products"][0])], expect=409)
    assert conflict["code"] == "client_request_mismatch"


def test_http_run_validation_errors(api: Api, shop: dict[str, Any]) -> None:
    key = uuid4()
    bad = http_run(api, shop, key, products=[], expect=422)
    assert bad["code"] == "invalid_product_list"
    key2 = uuid4()
    bad = http_run(api, shop, key2, horizon_days=0, expect=422)
    assert bad["code"] == "invalid_horizon"
    key3 = uuid4()
    bad = http_run(
        api,
        shop,
        key3,
        products=[str(shop["products"][0]), str(shop["products"][0])],
        expect=422,
    )
    assert bad["code"] == "duplicate_product"
