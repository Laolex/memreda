"""Opt-in measurement of synchronous ingestion (``make measure-ingestion``).

Not a correctness test and skipped by default. It prints one JSON line per case so the
numbers in docs/adr/0004 can be reproduced on any machine. All data is synthetic.

Procedure: for each size and dataset kind, upload one file over the HTTP stack (in-process
TestClient, local PostgreSQL 16 in Docker, filesystem object store), then time
validate and commit separately. ``MEMREDA_MEASURE_ROWS`` overrides the sizes.
"""

from __future__ import annotations

import json
import os
import resource
import time
from datetime import date, timedelta
from typing import Any

import pytest

from tests.fixtures.synthetic.builders import SYNTHETIC_BANNER, daily_profile, lines_profile
from tests.integration.ingestion_support import Api

pytestmark = pytest.mark.skipif(
    os.environ.get("MEMREDA_MEASURE_INGESTION") != "1",
    reason="set MEMREDA_MEASURE_INGESTION=1 (make measure-ingestion) to run measurements",
)

SIZES = [
    int(n) for n in os.environ.get("MEMREDA_MEASURE_ROWS", "5000,10000,20000,40000").split(",")
]
SKUS = [f"SKU-{i:03d}" for i in range(50)]


@pytest.fixture
def settings_overrides() -> dict[str, Any]:
    return {"ingest_max_rows": 500_000, "ingest_max_file_bytes": 200 * 1024 * 1024}


def build_file(kind: str, rows: int) -> bytes:
    start = date(2023, 1, 1)
    lines = [SYNTHETIC_BANNER]
    if kind == "daily":
        lines.append("Date,Item Code,Qty,Unit,Amount")
        for i in range(rows):
            stamp = (start + timedelta(days=i // len(SKUS))).strftime("%d/%m/%Y")
            lines.append(f"{stamp},{SKUS[i % len(SKUS)]},2,each,200.00")
    else:
        lines.append("Receipt,Line,Timestamp,Item Code,Qty,Price,Line Total")
        for i in range(rows):
            day = start + timedelta(days=i % 365)
            lines.append(f"R{i},1,{day} 10:00:00,{SKUS[i % len(SKUS)]},2,100.00,200.00")
    return ("\r\n".join(lines) + "\r\n").encode()


@pytest.mark.parametrize("rows", SIZES)
@pytest.mark.parametrize("kind", ["daily", "lines"])
def test_measure_synchronous_ingestion(api: Api, kind: str, rows: int) -> None:
    store = api.store()
    for sku in SKUS:
        api.product(sku)
    profile = api.profile(
        daily_profile(number={"decimal_separator": "."})
        if kind == "daily"
        else lines_profile(number={"decimal_separator": "."})
    )
    content = build_file(kind, rows)

    t0 = time.perf_counter()
    batch = api.upload(store, profile, content)
    t1 = time.perf_counter()
    validated = api.validate(batch["id"])
    t2 = time.perf_counter()
    committed = api.commit(batch["id"], validated["latest_run"])
    t3 = time.perf_counter()

    assert validated["latest_validation"]["rows_accepted"] == rows
    assert committed["observations_created"] == rows
    print(
        "MEASURE "
        + json.dumps(
            {
                "kind": kind,
                "rows": rows,
                "file_mib": round(len(content) / 2**20, 2),
                "upload_s": round(t1 - t0, 2),
                "validate_s": round(t2 - t1, 2),
                "commit_s": round(t3 - t2, 2),
                "validate_ms_per_row": round((t2 - t1) / rows * 1000, 3),
                "commit_ms_per_row": round((t3 - t2) / rows * 1000, 3),
                "process_peak_rss_mib_so_far": round(
                    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
                ),
            }
        )
    )
