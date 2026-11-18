"""SYNTHETIC probe: print the validation result hash for a fixed file.

Run as ``python -m tests.fixtures.synthetic.hash_probe`` in separate processes (with
different ``PYTHONHASHSEED`` values) to show the hash does not depend on process state.
The file deliberately contains delimiter and control characters in line ids, units and
product references.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from uuid import UUID
from zoneinfo import ZoneInfo

from memreda.catalog.api import AliasKind, BaseUnit, CatalogSnapshot, SnapshotProduct
from memreda.ingestion.domain.csv_reader import Limits
from memreda.ingestion.domain.profile import MappingProfileSpec
from memreda.ingestion.domain.validation import ActiveIndex, evaluate
from tests.fixtures.synthetic.builders import LINES_HEADER, csv_bytes, lines_profile

RICE = UUID("00000000-0000-4000-8000-000000000001")
NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
ROWS = [
    ("a\x1fb", "c", "2026-03-01 10:00:00", "RICE-KG", "2", "100", "200", "ba|g"),
    ("a", "b\x1fc", "2026-03-01 10:05:00", "RICE-KG", "3", "100.50", "301.50", "ba|g"),
    ('q"uote,', "x\ny", "2026-03-01 11:00:00", "RICE-KG", "1.5", "", "", ""),
    ("[1]", "\\", "2026-03-02 09:00:00", "M400", "0.25", "10", "2.50", "kg"),
]


def compute() -> str:
    catalog = CatalogSnapshot(
        {RICE: SnapshotProduct(RICE, "RICE-KG", BaseUnit.KG, {"ba|g": Decimal(50)})},
        {"RICE-KG": RICE},
        {("synthetic-pos", AliasKind.CODE, "m400"): RICE},
    )
    spec = lines_profile()
    spec["columns"]["unit"] = {"source_column": "Unit"}
    data = csv_bytes((*LINES_HEADER, "Unit"), ROWS)

    @contextmanager
    def open_stream():  # type: ignore[no-untyped-def]
        yield BytesIO(data)

    result = evaluate(
        open_stream=open_stream,
        spec=MappingProfileSpec.model_validate(spec),
        catalog=catalog,
        store_tz=ZoneInfo("Africa/Lagos"),
        now=NOW,
        limits=Limits(),
        load_active=lambda _s, _e: ActiveIndex(),
        on_row=lambda _o: None,
        on_blank=lambda _i: None,
    )
    if result.profile.rows_accepted != len(ROWS):
        raise SystemExit(f"probe rows were not all accepted: {result.profile.to_json()}")
    return result.result_sha256


if __name__ == "__main__":
    print(compute())
