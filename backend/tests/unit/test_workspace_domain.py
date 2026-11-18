"""Pure workspace logic: quality accounting, history events, issue catalogue, as_of rule."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from memreda.application.common import KNOWLEDGE_TICK, Invalid, resolve_knowledge_time
from memreda.ingestion.domain.daily_sales import (
    CensoringFlag,
    DailySalesEntry,
    DailySalesStatus,
    InventoryEvidence,
    SalesAggregate,
    fold_daily_sales,
)
from memreda.ingestion.domain.history import RunFacts, build_events
from memreda.ingestion.domain.issues import (
    FILE_LEVEL_CODES,
    ISSUE_INFO,
    IssueCode,
    Severity,
    issue_level,
    severity_of,
)
from memreda.ingestion.domain.quality import QualityAccumulator, QualityTotals, limitations
from tests.factories import T0

START = date(2026, 1, 1)


# ---------------------------------------------------------------- quality accounting


def entries(
    sales: dict[tuple[int, int], int],
    coverage: list[tuple[int, int]],
    zero_stock: set[tuple[int, int]],
    days: int = 10,
    products: int = 4,
) -> list[DailySalesEntry]:
    ids = [UUID(int=i + 1) for i in range(products)]
    return fold_daily_sales(
        product_ids=ids,
        start=START,
        end=START + timedelta(days=days - 1),
        aggregates=[
            SalesAggregate(ids[p], START + timedelta(days=d), Decimal(q), 1, True, (uuid4(),))
            for (p, d), q in sales.items()
        ],
        coverage=[(START + timedelta(days=a), START + timedelta(days=b)) for a, b in coverage],
        inventory=[
            InventoryEvidence(ids[p], START + timedelta(days=d), 1, 1) for p, d in zero_stock
        ],
    )


@pytest.mark.invariant("I-D18")
@given(
    sales=st.dictionaries(
        st.tuples(st.integers(0, 3), st.integers(0, 9)), st.integers(0, 50), max_size=30
    ),
    coverage=st.lists(
        st.tuples(st.integers(0, 9), st.integers(0, 9)).map(lambda t: (min(t), max(t))),
        max_size=3,
    ),
    zero_stock=st.sets(st.tuples(st.integers(0, 3), st.integers(0, 9)), max_size=10),
)
def test_every_product_day_is_counted_exactly_once_and_missing_is_never_zero(
    sales: dict[tuple[int, int], int],
    coverage: list[tuple[int, int]],
    zero_stock: set[tuple[int, int]],
) -> None:
    folded = entries(sales, coverage, zero_stock)
    acc = QualityAccumulator()
    acc.add_all(folded)
    totals = acc.totals()
    assert totals.product_days == len(folded) == 40
    assert totals.observed_days + totals.observed_zero_days + totals.missing_days == 40
    for product in acc.products.values():
        assert product.product_days == 10
        assert product.observed_days + product.observed_zero_days + product.missing_days == 10
    # Independent oracle: a day is "missing" iff there is no row and no covering claim.
    covered = {d for a, b in coverage for d in range(a, b + 1)}
    expected_missing = sum(
        1 for p in range(4) for d in range(10) if (p, d) not in sales and d not in covered
    )
    assert totals.missing_days == expected_missing
    assert totals.observed_days == len(sales)
    assert totals.possibly_censored_days == len(zero_stock)
    assert totals.censored_observed_days == len(zero_stock & set(sales))


def test_censored_sample_is_bounded_but_the_total_is_exact() -> None:
    folded = entries({}, [], {(p, d) for p in range(4) for d in range(10)})
    acc = QualityAccumulator(censored_sample_limit=5)
    acc.add_all(folded)
    assert len(acc.censored_days) == 5
    assert acc.censored_days_total == 40
    assert all(c.quantity_base_qty is None for c in acc.censored_days)  # missing stays null


def test_first_and_last_observed_dates_ignore_zero_and_missing_days() -> None:
    folded = entries({(0, 3): 2, (0, 6): 1}, [(0, 9)], set(), products=1)
    acc = QualityAccumulator()
    acc.add_all(folded)
    [only] = acc.products.values()
    assert (only.first_observed, only.last_observed) == (
        START + timedelta(days=3),
        START + timedelta(days=6),
    )
    assert only.observed_zero_days == 8


def _totals(**kw: int) -> QualityTotals:
    base = dict.fromkeys(QualityTotals.__dataclass_fields__, 0)
    base.update(kw)
    return QualityTotals(**base)


def codes_of(**kw: object) -> set[str]:
    args: dict[str, object] = {
        "totals": _totals(product_days=10, observed_days=10, days_without_inventory_evidence=0),
        "products_truncated": False,
        "window_days": 10,
        "coverage_record_count": 1,
        "pending_batches": 0,
    }
    args.update(kw)
    return {x.code for x in limitations(**args)}  # type: ignore[arg-type]


def test_limitations_state_what_the_numbers_cannot_say() -> None:
    assert codes_of(totals=_totals()) == {"no_observations"}
    assert codes_of(totals=_totals(product_days=10, missing_days=3, observed_days=7)) >= {
        "missing_days"
    }
    assert "no_coverage_claims" in codes_of(coverage_record_count=0)
    no_stock = _totals(product_days=10, observed_days=10, days_without_inventory_evidence=10)
    assert "no_inventory_evidence" in codes_of(totals=no_stock)
    some = _totals(product_days=10, observed_days=10, days_without_inventory_evidence=4)
    assert "partial_inventory_evidence" in codes_of(totals=some)
    assert "possibly_censored" in codes_of(
        totals=_totals(product_days=10, observed_days=10, possibly_censored_days=2)
    )
    assert {"products_truncated", "pending_batches", "window_capped"} <= codes_of(
        products_truncated=True, pending_batches=2, window_days=366
    )


def test_missing_days_warning_says_unknown_not_zero() -> None:
    [msg] = [
        x.message
        for x in limitations(
            _totals(product_days=10, missing_days=3, observed_days=7),
            products_truncated=False,
            window_days=10,
            coverage_record_count=1,
            pending_batches=0,
        )
        if x.code == "missing_days"
    ]
    assert "not zero" in msg
    assert "3 product-days" in msg


def test_censoring_flags_are_consistent_with_status() -> None:
    folded = entries({(0, 1): 5}, [], {(0, 1), (1, 2)}, products=2, days=3)
    by = {(e.product_id.int - 1, e.business_date.day - 1): e for e in folded}
    assert by[(0, 1)].censoring is CensoringFlag.POSSIBLY_CENSORED
    assert by[(0, 1)].status is DailySalesStatus.OBSERVED
    assert by[(1, 2)].status is DailySalesStatus.MISSING  # stock-out day without sales data
    assert by[(1, 2)].quantity_base_qty is None


# ---------------------------------------------------------------- history events


def test_history_events_are_ordered_and_state_what_is_not_recorded() -> None:
    t = T0
    runs = [
        RunFacts(1, "validated", 10, 8, 2, "a@x.test", t + timedelta(minutes=1)),
        RunFacts(2, "validated", 10, 10, 0, "a@x.test", t + timedelta(minutes=5)),
    ]
    events = build_events(
        origin="upload",
        state="retracted",
        original_filename="sales.csv",
        created_by="a@x.test",
        created_at=t,
        updated_at=t + timedelta(hours=2),
        committed_at=t + timedelta(minutes=9),
        committed_by="b@x.test",
        runs=runs,
        retraction=(t + timedelta(hours=2), "c@x.test", "wrong store"),
    )
    assert [e.type for e in events] == [
        "uploaded",
        "validated",
        "validated",
        "committed",
        "retracted",
    ]
    assert [e.at for e in events] == sorted(e.at for e in events)
    assert events[-1].detail == {"reason": "wrong store"}
    assert events[-1].by == "c@x.test"
    assert events[2].detail["run_number"] == 2


def test_a_rejected_batch_does_not_invent_an_actor() -> None:
    [uploaded, rejected] = build_events(
        origin="upload",
        state="rejected",
        original_filename=None,
        created_by="a@x.test",
        created_at=T0,
        updated_at=T0 + timedelta(minutes=3),
        committed_at=None,
        committed_by=None,
        runs=[],
        retraction=None,
    )
    assert (uploaded.type, rejected.type) == ("uploaded", "rejected")
    assert rejected.by is None
    assert rejected.detail == {"actor": "not recorded"}


def test_failed_validation_is_its_own_event() -> None:
    events = build_events(
        origin="seed",
        state="failed",
        original_filename="x.csv",
        created_by="s",
        created_at=T0,
        updated_at=T0,
        committed_at=None,
        committed_by=None,
        runs=[RunFacts(1, "failed", 0, 0, 0, "s", T0 + timedelta(seconds=1))],
        retraction=None,
    )
    assert [e.type for e in events] == ["uploaded", "validation_failed"]
    assert events[0].detail["origin"] == "seed"


# ---------------------------------------------------------------- the issue catalogue


def test_every_issue_code_has_a_complete_explanation() -> None:
    assert set(ISSUE_INFO) == set(IssueCode)
    for code, info in ISSUE_INFO.items():
        assert info.title.strip(), code
        assert info.meaning.strip(), code
        assert info.remedy.strip(), code
        assert not info.title.endswith("."), code


def test_levels_and_severities_are_consistent() -> None:
    for code in IssueCode:
        assert issue_level(code) == ("file" if code in FILE_LEVEL_CODES else "row")
        if code in FILE_LEVEL_CODES:
            assert severity_of(code) is Severity.ERROR


@pytest.mark.parametrize(
    "code", [IssueCode.NEGATIVE_QUANTITY, IssueCode.UNKNOWN_PRODUCT, IssueCode.INVALID_NUMBER]
)
def test_rejection_texts_never_promise_silent_fixes(code: IssueCode) -> None:
    text = (ISSUE_INFO[code].meaning + ISSUE_INFO[code].remedy).lower()
    assert "assume" not in text
    assert "automatically" not in text


# ---------------------------------------------------------------- knowledge time rule


NOW = datetime(2026, 3, 2, 12, 0, tzinfo=T0.tzinfo)


def test_default_knowledge_time_is_just_before_now() -> None:
    assert resolve_knowledge_time(NOW, None) == NOW - KNOWLEDGE_TICK


def test_knowledge_time_must_be_strictly_earlier_and_aware() -> None:
    assert resolve_knowledge_time(NOW, NOW - KNOWLEDGE_TICK) == NOW - KNOWLEDGE_TICK
    for bad in (NOW, NOW + timedelta(seconds=1)):
        with pytest.raises(Invalid) as info:
            resolve_knowledge_time(NOW, bad)
        assert info.value.code == "as_of_in_future"
    with pytest.raises(Invalid) as info:
        resolve_knowledge_time(NOW, datetime(2026, 1, 1))  # noqa: DTZ001 - deliberately naive
    assert info.value.code == "invalid_as_of"
