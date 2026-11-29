"""Knowledge-time replay (class B) on progressively uploaded history (task 12; I-E11, I-F1).

Synthetic timeline. Old exports up to 21 Dec 2025 are loaded at once on Monday 22 Dec. From then
on each Monday at 05:00 Lagos time the previous Monday-Sunday week is uploaded, except week 3
(12-18 Jan), which is held back and uploaded after week 9. Origins are Sundays, so at each
origin's knowledge time (Monday 06:00) every on-time week up to the origin is known.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from memreda.core.clock import FixedClock
from tests.fixtures.synthetic.builders import daily_profile, inventory_profile
from tests.integration.ingestion_support import Api
from tests.integration.test_forecast_preview import ingest, new_product, sales_rows

LAGOS = ZoneInfo("Africa/Lagos")
START = date(2025, 12, 22)  # a Monday
WEEKS = 10
LATE_WEEK = 3
URL = "/api/v1/backtests"


def at(day: date, hour: int) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=LAGOS).astimezone(UTC)


def week(w: int) -> tuple[date, date]:
    return START + timedelta(days=7 * w), START + timedelta(days=7 * w + 6)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(at(START, 5))


def move_to(clock: FixedClock, instant: datetime) -> None:
    clock.advance(max(timedelta(0), instant - clock.now()))


@pytest.fixture
def history(api: Api, clock: FixedClock) -> dict[str, Any]:
    shop = {
        "store": api.store(),
        "daily": api.profile(daily_profile(), "pos-daily"),
        "stock": api.profile(inventory_profile(), "stock-count"),
    }
    products = [new_product(api, sku) for sku in ("MILK", "BREAD")]

    def upload(first: date, last: date) -> dict[str, Any]:
        rows = sales_rows("MILK", first=first, last=last) + sales_rows(
            "BREAD", first=first, last=last, qty=lambda d: 3 + d.toordinal() % 4
        )
        return ingest(api, shop, rows)

    batches = {"backfill": upload(START - timedelta(days=200), START - timedelta(days=1))}
    for w in range(WEEKS):
        move_to(clock, at(week(w)[1] + timedelta(days=1), 5))
        if w != LATE_WEEK:
            batches[f"week{w}"] = upload(*week(w))
    batches["late"] = upload(*week(LATE_WEEK))
    return {"shop": shop, "products": products, "batches": batches}


def backtest(api: Api, history: dict[str, Any], expect: int = 200, **extra: Any) -> Any:
    body = {
        "store_id": history["shop"]["store"],
        "product_ids": history["products"],
        "horizon_days": 7,
        "n_origins": 6,
        **extra,
    }
    return api.post(URL, body, expect=expect)


SUNDAYS = [week(w)[1] for w in range(2, 8)]  # 11 Jan .. 15 Feb


@pytest.mark.invariant("I-E11")
@pytest.mark.invariant("I-F1")
def test_each_origin_is_replayed_with_what_was_known_then(
    api: Api, history: dict[str, Any]
) -> None:
    body = backtest(api, history, evidence_class="B")
    assert body["evidence_class"] == "B_knowledge_time_replay"
    assert body["notice"]["code"] == "L-E2"
    assert body["origins"] == [d.isoformat() for d in SUNDAYS]
    assert body["origins_excluded"] == {}
    rows = {r["origin"]: r for r in body["origin_knowledge"]}
    first = rows[SUNDAYS[0].isoformat()]
    assert first["knowledge_time"] == at(SUNDAYS[0] + timedelta(days=1), 6).isoformat()
    # a week after the day after the last target: 00:00 Lagos on Monday 26 Jan
    assert first["actuals_as_of"] == at(SUNDAYS[0] + timedelta(days=15), 0).isoformat()
    assert first["known_fraction"] == "1.0000"
    for later in SUNDAYS[1:]:  # the held-back week was not known at these origins
        assert rows[later.isoformat()]["known_fraction"] == "0.9615"  # 175 of 182 days
        assert rows[later.isoformat()]["included"] is True
    # What the replay refuses to use, against class A reading everything known now:
    # * at 18 Jan the held-back week was the last week of training, so the store looked stale
    #   and the data gate refused to forecast (as it would have done that morning);
    # * the 11 Jan targets are the held-back week, unknown a week after them: missing actuals.
    replay_a = backtest(api, history, as_of=body["as_of"], last_origin=SUNDAYS[-1].isoformat())
    assert replay_a["origins"] == body["origins"]
    assert body["folds_rejected_by_data_gate"] == {"stale_history": 2}
    assert replay_a["folds_rejected_by_data_gate"] == {}
    for model, block in body["metrics"].items():
        assert block["counts"]["missing"] == 2 * 7
        assert block["counts"]["total"] == 2 * 5 * 7
        assert replay_a["metrics"][model]["counts"]["missing"] == 0
        assert replay_a["metrics"][model]["counts"]["total"] == 2 * 6 * 7


@pytest.mark.invariant("I-E11")
def test_origins_known_too_poorly_are_left_out_and_counted(
    api: Api, history: dict[str, Any]
) -> None:
    body = backtest(api, history, evidence_class="B", min_known_fraction="0.97")
    assert body["origins_excluded"] == {"knowledge_time_unreconstructable": 5}
    included = [r["origin"] for r in body["origin_knowledge"] if r["included"]]
    assert included == [SUNDAYS[0].isoformat()]
    reasons = {r["reason"] for r in body["origin_knowledge"] if not r["included"]}
    assert reasons == {"knowledge_time_unreconstructable"}


@pytest.mark.invariant("I-E11")
def test_origins_whose_actuals_are_not_yet_mature_are_refused_not_scored_early(
    api: Api, history: dict[str, Any]
) -> None:
    latest = week(WEEKS - 1)[1] - timedelta(days=7)  # targets end on the last uploaded day
    problem = backtest(
        api, history, 422, evidence_class="B", last_origin=latest.isoformat(), n_origins=1
    )
    assert problem["code"] == "no_scorable_origin"
    assert problem["excluded_origins"] == {"actuals_not_mature": 1}
    # class A has no maturity rule and scores the same origin
    assert backtest(api, history, last_origin=latest.isoformat(), n_origins=1)["origins"]


@pytest.mark.invariant("I-D11")
def test_a_replay_at_a_fixed_knowledge_time_ignores_later_retractions(
    api: Api, history: dict[str, Any]
) -> None:
    before = backtest(api, history, evidence_class="B")
    batch = history["batches"]["week5"]["batch"]["id"]
    api.post(f"/api/v1/import-batches/{batch}/retract", {"reason": "Synthetic: wrong"}, expect=200)
    assert backtest(api, history, evidence_class="B", as_of=before["as_of"]) == before
    after = backtest(api, history, evidence_class="B")
    assert after["origin_knowledge"] != before["origin_knowledge"]  # not vacuous
