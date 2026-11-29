"""Daily sales name the coverage claim behind a covered zero (all data synthetic)."""

from __future__ import annotations

import pytest

from tests.fixtures.synthetic.builders import DAILY_HEADER, csv_bytes, daily_profile
from tests.integration.ingestion_support import Api


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    store = api.store()
    milk = api.product("MILK-400G", aliases=("M400",))
    return {"store": store, "milk": milk, "daily": api.profile(daily_profile(), "pos-daily")}


@pytest.mark.invariant("I-D11")
def test_covered_zero_carries_the_claim_batch_until_it_is_retracted(
    api: Api, shop: dict[str, str]
) -> None:
    done = api.ingest(
        shop["store"],
        shop["daily"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "MILK-400G", "4", "", "")]),
        coverage=("2026-02-01", "2026-02-03"),
    )
    batch_id, known = done["batch"]["id"], done["batch"]["committed_at"]
    milk, store = shop["milk"], shop["store"]

    def entry(as_of: str | None, day: str) -> dict[str, object]:
        return api.daily(store, [milk], "2026-02-01", "2026-02-03", as_of)[(milk, day)]

    assert entry(None, "2026-02-01")["coverage_batch_id"] is None  # a real sale
    zero = entry(None, "2026-02-02")
    assert (zero["status"], zero["coverage_batch_id"]) == ("observed_zero", batch_id)

    api.post(
        f"/api/v1/import-batches/{batch_id}/retract", {"reason": "Synthetic: test"}, expect=200
    )
    assert entry(None, "2026-02-02")["status"] == "missing"
    assert entry(None, "2026-02-02")["coverage_batch_id"] is None
    # as known before the retraction the claim is still named (history is not rewritten)
    assert entry(known, "2026-02-02")["coverage_batch_id"] == batch_id
