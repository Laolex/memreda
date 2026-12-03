"""canon-v1 values and the task 19 hash formats (design 7.2a). Synthetic values only.

The golden hashes pin ``fcast-request-v1`` and ``fcast-run-v1``: if one changes, either the
encoding changed by accident or a new format version is needed (stored hashes would break).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Any
from uuid import UUID

import pytest

from memreda.core.canonical import canonical_json, canonical_value
from memreda.forecasting.api import request_sha256, run_sha256
from tests.fixtures.synthetic.forecast_records import run, series

LAGOS = timezone(timedelta(hours=1))


class Colour(StrEnum):
    RED = "red"


def test_values_normalise_to_one_fully_specified_text() -> None:
    value = {
        "decimal": Decimal("2.500000"),
        "fraction": Fraction(6, 8),
        "lagos_time": datetime(2026, 3, 2, 6, 0, tzinfo=LAGOS),
        "date": date(2026, 3, 1),
        "uuid": UUID("A1B2C3D4-0000-4000-8000-000000000001"),
        "enum": Colour.RED,
        "tuple": (1, 2),
        "none": None,
        "flag": True,
        "cafe\u0301": "cafe\u0301",  # decomposed e + combining acute, key and value
    }
    assert canonical_json(canonical_value(value)) == (
        '{"caf\\u00e9":"caf\\u00e9","date":"2026-03-01","decimal":"2.5",'
        '"enum":"red","flag":true,"fraction":"3/4","lagos_time":"2026-03-02T05:00:00.000000Z",'
        '"none":null,"tuple":[1,2],"uuid":"a1b2c3d4-0000-4000-8000-000000000001"}'
    )


@pytest.mark.parametrize(
    "bad",
    [
        1.5,
        float("nan"),
        Decimal("Infinity"),
        datetime(2026, 3, 2, 6, 0),  # noqa: DTZ001 - naive on purpose
        {1: "x"},  # non-string key
        {"e\u0301": 1, "\u00e9": 2},  # keys equal after NFC
        {1, 2},  # sets have no order
        2**63,
        object(),
    ],
    ids=["float", "nan", "infinite_decimal", "naive_datetime", "int_key", "nfc_collision",
         "set", "int_too_large", "object"],
)  # fmt: skip
def test_values_without_a_specified_text_are_refused(bad: object) -> None:
    with pytest.raises(ValueError, match=r"canonical|range|keys|collide|decimal"):
        canonical_value(bad)


GOLDEN_REQUEST = "c5e8e359b168364ad9218d7297a2e080b994e338a411ed1842a0bd6ea6f2bf51"
REQUEST: dict[str, Any] = {
    "tenant_id": UUID(int=1),
    "store_id": UUID(int=2),
    "product_ids": (UUID(int=3), UUID(int=4)),
    "origin_date": date(2026, 3, 1),
    "horizon_days": 14,
    "as_of": None,
    "seed": 0,
    "policy_id": "slice_v0",
}


def test_the_request_fingerprint_is_pinned_and_sensitive_to_every_field() -> None:
    base = request_sha256(**REQUEST)
    assert base == GOLDEN_REQUEST
    variants: list[dict[str, Any]] = [
        {"tenant_id": UUID(int=9)},
        {"store_id": UUID(int=9)},
        {"product_ids": (UUID(int=4), UUID(int=3))},  # order matters
        {"origin_date": date(2026, 3, 2)},
        {"horizon_days": 13},
        {"as_of": datetime(2026, 3, 2, tzinfo=UTC)},
        {"seed": 1},
        {"policy_id": "rule_v1"},
    ]
    hashes = {request_sha256(**(REQUEST | v)) for v in variants}
    assert len(hashes) == len(variants)
    assert base not in hashes


def test_the_same_instant_in_another_offset_is_the_same_request() -> None:
    utc = request_sha256(**(REQUEST | {"as_of": datetime(2026, 3, 2, 5, tzinfo=UTC)}))
    lagos = request_sha256(**(REQUEST | {"as_of": datetime(2026, 3, 2, 6, tzinfo=LAGOS)}))
    assert utc == lagos


def test_the_run_hash_covers_stored_evidence_and_ignores_only_ids_and_generation_time() -> None:
    product = UUID(int=5)
    record = run(UUID(int=6), (series(product), series(product, role="baseline",
                 model="historical_mean", with_windows=False)), id=UUID(int=7))  # fmt: skip
    from dataclasses import replace

    new_ids = tuple(replace(s, id=UUID(int=100 + i)) for i, s in enumerate(record.series))
    later = record.generated_at + timedelta(days=1)
    same = replace(record, id=UUID(int=8), generated_at=later, series=new_ids)
    assert run_sha256(same) == run_sha256(record)
    primary = record.series[0]
    changed = [
        replace(record, seed=8),
        replace(record, requested_by="someone@synthetic.test"),
        replace(record, series=(replace(primary, model_params={"alpha": "1/10"}),
                                *record.series[1:])),
        replace(record, series=(replace(primary, quality_flags=()), *record.series[1:])),
        replace(record, series=(replace(primary, points=(replace(primary.points[0],
                mean_base_qty=Decimal("2.6")), *primary.points[1:])), *record.series[1:])),
    ]  # fmt: skip
    assert len({run_sha256(r) for r in changed} | {run_sha256(record)}) == len(changed) + 1
