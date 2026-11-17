"""Large-file behaviour: bounded memory in the pipeline, and an end-to-end time guard.

The time bound is a generous regression guard on this machine, not a
performance claim. Measured numbers are recorded in docs/adr/0004.
"""

from __future__ import annotations

import time
import tracemalloc
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from memreda.catalog.api import BaseUnit, CatalogSnapshot, SnapshotProduct
from memreda.ingestion.domain.csv_reader import Limits
from memreda.ingestion.domain.profile import MappingProfileSpec
from memreda.ingestion.domain.validation import ActiveIndex, RowOutcome, evaluate
from tests.fixtures.synthetic.builders import (
    DAILY_HEADER,
    SYNTHETIC_BANNER,
    daily_profile,
    lines_profile,
)
from tests.integration.ingestion_support import Api
from tests.unit.test_ingestion_validation import NOW

SKUS = [f"SKU-{i:03d}" for i in range(50)]
PRODUCTS = {sku: uuid4() for sku in SKUS}
CATALOG = CatalogSnapshot(
    {pid: SnapshotProduct(pid, sku, BaseUnit.EACH) for sku, pid in PRODUCTS.items()},
    dict(PRODUCTS),
    {},
)


def _write_lines_file(path: Path, rows: int) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(SYNTHETIC_BANNER + "\r\n")
        f.write("Receipt,Line,Timestamp,Item Code,Qty,Price,Line Total\r\n")
        for i in range(rows):
            day = date(2025, 1, 1) + timedelta(days=i % 365)
            f.write(f"R{i},1,{day} 10:00:00,{SKUS[i % 50]},1,100,100\r\n")


def _peak_bytes(path: Path, spec: dict[str, object]) -> tuple[int, int]:
    @contextmanager
    def open_stream() -> Iterator[BinaryIO]:
        with path.open("rb") as handle:
            yield handle

    count = 0

    def on_row(_: RowOutcome) -> None:
        nonlocal count
        count += 1

    tracemalloc.start()
    try:
        evaluate(
            open_stream=open_stream,
            spec=MappingProfileSpec.model_validate(spec),
            catalog=CATALOG,
            store_tz=ZoneInfo("Africa/Lagos"),
            now=NOW,
            limits=Limits(),
            load_active=lambda _s, _e: ActiveIndex(),
            on_row=on_row,
            on_blank=lambda _: None,
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, count


def test_pipeline_memory_does_not_grow_with_rows_when_there_are_no_keys(tmp_path: Path) -> None:
    """Lines without line ids have no identity keys, so memory should be flat in N."""
    spec = lines_profile(line_id=False)
    small, large = tmp_path / "small.csv", tmp_path / "large.csv"
    _write_lines_file(small, 1_000)
    _write_lines_file(large, 8_000)
    peak_small, n_small = _peak_bytes(small, spec)
    peak_large, n_large = _peak_bytes(large, spec)
    assert (n_small, n_large) == (1_000, 8_000)
    # 8x the rows: allow 1.5x memory for allocator noise and the 365 distinct dates.
    assert peak_large < 1.5 * peak_small + 512 * 1024, (peak_small, peak_large)


def test_keyed_memory_is_bounded_per_identity_key(tmp_path: Path) -> None:
    """Keyed files hold one entry per distinct key; check the per-row cost stays small."""
    spec = lines_profile(line_id=True)
    path = tmp_path / "keyed.csv"
    _write_lines_file(path, 8_000)
    peak, n = _peak_bytes(path, spec)
    assert n == 8_000
    assert peak / n < 1_000, f"{peak / n:.0f} bytes per row"


@pytest.mark.invariant("I-D4")
def test_twenty_thousand_rows_end_to_end(api: Api) -> None:
    store = api.store()
    for sku in SKUS:
        api.product(sku)
    profile = api.profile(daily_profile(number={"decimal_separator": "."}))
    start = date(2024, 1, 1)
    lines = [SYNTHETIC_BANNER, ",".join(DAILY_HEADER)]
    for d in range(400):
        day = (start + timedelta(days=d)).strftime("%d/%m/%Y")
        lines.extend(f"{day},{sku},2,," for sku in SKUS)
    content = ("\r\n".join(lines) + "\r\n").encode()

    started = time.perf_counter()
    batch = api.upload(store, profile, content)
    validated = api.validate(batch["id"])
    after_validate = time.perf_counter()
    committed = api.commit(batch["id"], validated["latest_run"])
    finished = time.perf_counter()

    assert validated["latest_validation"]["rows_accepted"] == 20_000
    assert committed["observations_created"] == 20_000
    print(
        f"\n20k rows: validate {after_validate - started:.1f}s, "
        f"commit {finished - after_validate:.1f}s"
    )
    assert finished - started < 120, "regression guard: 20k rows took over 2 minutes"
