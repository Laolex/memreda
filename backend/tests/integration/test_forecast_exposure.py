"""Exposure evidence from all history (oracle-forecasting task 10; I-F20, I-F1, I-D11).

All data is synthetic. The window is 182 days; evidence is searched over every committed day.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from tests.fixtures.synthetic.builders import (
    INVENTORY_HEADER,
    csv_bytes,
    daily_profile,
    inventory_profile,
)
from tests.integration.ingestion_support import Api
from tests.integration.test_forecast_preview import (
    ORIGIN,
    day_offset,
    dmy,
    ingest,
    new_product,
    preview,
    sales_rows,
)

WINDOW_START = ORIGIN - timedelta(days=181)
LONG_AGO = ORIGIN - timedelta(days=300)  # outside the window


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    return {
        "store": api.store(),
        "daily": api.profile(daily_profile(), "pos-daily"),
        "stock": api.profile(inventory_profile(), "stock-count"),
    }


def only(body: dict[str, Any]) -> dict[str, Any]:
    [series] = body["series"]
    assert isinstance(series, dict)
    return series


def summary(body: dict[str, Any]) -> dict[str, Any]:
    result = only(body)["data_summary"]
    assert isinstance(result, dict)
    return result


def claim_zeros(api: Api, shop: dict[str, str], first: date, last: date) -> dict[str, Any]:
    """A batch with rows for a helper product only, claiming every sale of every product over
    [first, last]: for any other product those days become true (covered) zeros."""
    rows = sales_rows("FILLER", first=first, last=last)
    return ingest(api, shop, rows, coverage=(first.isoformat(), last.isoformat()))


@pytest.fixture
def setup(api: Api, shop: dict[str, str]) -> dict[str, Any]:
    """A product sold once 300 days ago, then claimed zeros for most of the window, then sales
    in the last 30 days."""
    new_product(api, "FILLER")
    product = new_product(api, "SLOW")
    old_sale = ingest(api, shop, [(dmy(LONG_AGO), "SLOW", 5, "", "")])
    claim = claim_zeros(api, shop, WINDOW_START, day_offset(30))
    recent = ingest(api, shop, sales_rows("SLOW", first=day_offset(29)))
    return {"product": product, "old_sale": old_sale, "claim": claim, "recent": recent}


@pytest.mark.invariant("I-F20")
def test_a_sale_before_the_window_keeps_the_covered_zeros_as_real_zeros(
    api: Api, shop: dict[str, str], setup: dict[str, Any]
) -> None:
    body = preview(api, shop, [setup["product"]], compare={"origins": 0})
    s = summary(body)
    assert s["exposure_basis"] == "all_history"
    assert s["exposure_start"] == LONG_AGO.isoformat()
    assert s["leading_days_masked"] == 0
    assert s["n_pre_exposure"] == 0
    assert s["n_zero"] == 152  # the claimed days are zero sales, not "not yet on sale"
    flags = {f["code"] for f in only(body)["primary"]["flags"]}
    assert not flags & {"leading_days_masked", "exposure_unestablished", "exposure_window_only"}


@pytest.mark.invariant("I-F20")
@pytest.mark.invariant("I-D11")
def test_withdrawing_the_old_sale_changes_exposure_only_for_later_knowledge_times(
    api: Api, shop: dict[str, str], setup: dict[str, Any]
) -> None:
    known = setup["recent"]["batch"]["committed_at"]
    api.post(
        f"/api/v1/import-batches/{setup['old_sale']['batch']['id']}/retract",
        {"reason": "Synthetic: wrong product"},
        expect=200,
    )
    after = summary(preview(api, shop, [setup["product"]], compare={"origins": 0}))
    assert after["exposure_start"] == day_offset(29).isoformat()  # the first sale that remains
    assert after["leading_days_masked"] == 152  # the claimed zeros are now before exposure
    assert after["n_pre_exposure"] == 152
    before = summary(preview(api, shop, [setup["product"]], as_of=known, compare={"origins": 0}))
    assert before["exposure_start"] == LONG_AGO.isoformat()  # history is not rewritten
    assert before["leading_days_masked"] == 0


@pytest.mark.invariant("I-F20")
def test_a_positive_stock_count_is_exposure_evidence_and_a_zero_count_is_not(
    api: Api, shop: dict[str, str]
) -> None:
    new_product(api, "FILLER")
    product = new_product(api, "SHELF")
    claim_zeros(api, shop, WINDOW_START, day_offset(30))
    ingest(api, shop, sales_rows("SHELF", first=day_offset(29)))
    counts = [
        (day_offset(100).isoformat(), "SHELF", 0),  # zero on hand: not evidence of sale
        (day_offset(80).isoformat(), "SHELF", 12),  # on the shelf: evidence
    ]
    api.ingest(shop["store"], shop["stock"], csv_bytes(INVENTORY_HEADER, counts))
    s = summary(preview(api, shop, [product], compare={"origins": 0}))
    assert s["exposure_start"] == day_offset(80).isoformat()
    # claimed zeros before the positive count are masked; the day with the zero count is
    # censored (its own state), and claimed zeros from the count onwards are real zeros
    assert s["n_pre_exposure"] == 101 - 1
    assert s["n_censored"] == 1
    assert s["n_zero"] == 51


@pytest.mark.invariant("I-F1")
@pytest.mark.invariant("I-F20")
def test_a_first_sale_after_the_origin_is_not_evidence_at_that_origin(
    api: Api, shop: dict[str, str]
) -> None:
    new_product(api, "FILLER")
    product = new_product(api, "LATER")
    claim_zeros(api, shop, WINDOW_START, day_offset(21))  # sales may not fall inside a claim
    early_origin = day_offset(40)
    ingest(api, shop, sales_rows("LATER", first=day_offset(20)))  # all after the early origin
    body = preview(api, shop, [product], origin=early_origin.isoformat(), compare={"origins": 0})
    s = summary(body)
    assert s["exposure_start"] is None  # the sales from day -20 must not leak back
    assert only(body)["reason_code"] == "no_demand_observed"
    assert s["n_pre_exposure"] == 0


def test_the_forecast_states_which_exposure_evidence_it_used(
    api: Api, shop: dict[str, str], setup: dict[str, Any]
) -> None:
    """The exposure basis and start are part of the provenance (and of the input hash)."""
    prov = only(preview(api, shop, [setup["product"]], compare={"origins": 0}))["provenance"]
    assert prov["exposure"]["basis"] == "all_history"
    assert prov["exposure"]["start"] == LONG_AGO.isoformat()
