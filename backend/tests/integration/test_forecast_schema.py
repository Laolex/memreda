"""Migration 0006 and the forecast run repository (oracle-forecasting task 18). Synthetic data.

Requirements checked here: a stored run is a policy-agnostic, immutable record of a forecasting
decision (task 17 checkpoint), I-F6 (immutability), I-F15 (value_kind), I-F18 (run
completeness, checked at commit), I-F21 (no rows for a not-produced series), and tenant
isolation. Tests commit (each uses a fresh tenant), because completeness is a deferred check
that only fires at commit.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import JSON, Connection, Engine, insert, select, text
from sqlalchemy.exc import DBAPIError

from memreda.core.clock import FixedClock
from memreda.core.tenants import create_tenant
from memreda.forecasting.domain.records import InvalidRecord, RunAlreadyExists, RunRecord
from memreda.forecasting.persistence.repository import SqlForecastRunRepository
from memreda.forecasting.persistence.tables import (
    forecast_point,
    forecast_run,
    forecast_series,
    forecast_window,
)
from tests.factories import T0
from tests.fixtures.synthetic.forecast_records import (
    INELIGIBLE,
    NOT_APPLICABLE,
    NOT_EVALUATED,
    NOT_TRIED,
    SELECTED,
    SKIPPED,
    TEST_TSB_FIRST,
    chain,
    run,
    series,
)
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api

TABLES = ("forecast_run", "forecast_series", "forecast_point", "forecast_window")


@contextmanager
def tx(engine: Engine, tenant: UUID) -> Iterator[Connection]:
    """One committed transaction as the app role, tenant set for Row-Level Security."""
    with engine.connect() as conn, conn.begin():
        set_tenant(conn, tenant)
        yield conn


@pytest.fixture
def shop(api: Api) -> dict[str, Any]:
    return {
        "tenant": api.tenant_id,
        "store": UUID(api.store()),
        "products": [UUID(api.product(f"SKU-{i}")) for i in range(3)],
    }


def full_run(shop: dict[str, Any], **kw: Any) -> RunRecord:
    """Three products under the test-only policy: tsb_empirical selected with windows, a
    baseline without windows, and one product not produced."""
    a, b, c = shop["products"]
    rows = (
        series(a),
        series(
            b,
            model="historical_mean",
            fallback=chain(
                ("tsb_empirical", INELIGIBLE, ("too_few_positive_days",)),
                ("historical_mean", SELECTED, ()),
            ),
            with_windows=False,
        ),
        series(c, produced=False),
        series(a, role="baseline", model="historical_mean", with_windows=False),
        series(
            b,
            role="baseline",
            model="naive",
            fallback=chain(
                ("historical_mean", SKIPPED, ("same_model_as_primary",)),
                ("naive", SELECTED, ()),
            ),
            with_windows=False,
        ),
    )
    return run(shop["store"], rows, **kw)


def store(engine: Engine, tenant: UUID, record: RunRecord) -> None:
    with tx(engine, tenant) as conn:
        SqlForecastRunRepository(conn, tenant).insert_run(record)


def load(engine: Engine, tenant: UUID, run_id: UUID) -> RunRecord | None:
    with tx(engine, tenant) as conn:
        return SqlForecastRunRepository(conn, tenant).get_run(run_id)


def test_a_run_of_a_test_only_policy_is_stored_and_read_back_exactly(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    """The test-only policy selects tsb_empirical, which the approved rule_v1 never does: the
    stored record keeps that decision, its policy and every candidate, not the active policy."""
    record = full_run(shop)
    store(app_engine, shop["tenant"], record)
    stored = load(app_engine, shop["tenant"], record.id)
    assert stored == record
    assert stored is not None
    assert (stored.policy_id, stored.policy_version) == ("test_tsb_first", "1")
    assert stored.config["policy"] == TEST_TSB_FIRST.canonical()
    primary = stored.series[0]
    assert (primary.requested_model, primary.model_id) == ("tsb_empirical", "tsb_empirical")
    assert [(e.model_id, e.status) for e in primary.fallback_chain] == [
        ("tsb_empirical", SELECTED),
        ("historical_mean", NOT_TRIED),
    ]
    assert len(primary.windows) == 7
    assert stored.series[1].requested_model != stored.series[1].model_id  # a fallback
    assert stored.series[1].windows_unavailable_reason == "no_joint_distribution"
    assert [s.product_id for s in stored.series] == [s.product_id for s in record.series]
    with tx(app_engine, shop["tenant"]) as conn:
        found = SqlForecastRunRepository(conn, shop["tenant"]).find_run_by_client_request(
            record.client_request_id
        )
    assert found == record


def test_a_policy_condition_that_excluded_a_model_is_kept_apart_from_ineligibility(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    """rule_v1-shaped chain: negbin not applicable (series not smooth), historical_mean
    selected, comparators absent. Eligibility, applicability and selection stay distinct."""
    a = shop["products"][0]
    rule = TEST_TSB_FIRST.__class__(
        "rule_like_test", "1", ("negbin", "historical_mean"), ("naive",), ()
    )
    primary = series(a, model="historical_mean", with_windows=False, fallback=chain(
        ("negbin", NOT_APPLICABLE, ("rule:class_not_smooth",)),
        ("historical_mean", SELECTED, ()),
    ))  # fmt: skip
    baseline = series(a, role="baseline", model="naive", with_windows=False,
                      fallback=chain(("naive", SELECTED, ())))  # fmt: skip
    record = run(shop["store"], (primary, baseline), policy=rule)
    store(app_engine, shop["tenant"], record)
    stored = load(app_engine, shop["tenant"], record.id)
    assert stored == record
    assert stored is not None
    first = stored.series[0].fallback_chain[0]
    assert (first.status, first.reasons) == (NOT_APPLICABLE, ("rule:class_not_smooth",))


def test_the_same_client_request_twice_is_refused_and_leaves_only_the_first(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    first = full_run(shop)
    store(app_engine, shop["tenant"], first)
    again = full_run(shop, client_request_id=first.client_request_id)
    with pytest.raises(RunAlreadyExists):
        store(app_engine, shop["tenant"], again)
    assert load(app_engine, shop["tenant"], again.id) is None
    assert load(app_engine, shop["tenant"], first.id) == first


def refused(engine: Engine, tenant: UUID, action: Any) -> str:
    """Run ``action(conn)`` in a transaction that must fail (now or at commit). Returns the
    database error text so a test can check which rule refused it."""
    with pytest.raises(DBAPIError) as caught, tx(engine, tenant) as conn:
        action(conn)
    return str(caught.value.orig)


def copy_row(conn: Connection, table: Any, where: Any, **changes: Any) -> None:
    row = dict(conn.execute(select(table).where(where)).mappings().one())
    conn.execute(insert(table).values(**(row | changes)))


@pytest.fixture
def stored(app_engine: Engine, shop: dict[str, Any]) -> RunRecord:
    record = full_run(shop)
    store(app_engine, shop["tenant"], record)
    return record


@pytest.mark.invariant("I-F6")
@pytest.mark.parametrize("table", TABLES)
def test_the_app_role_cannot_update_delete_or_truncate_stored_forecasts(
    app_engine: Engine, shop: dict[str, Any], stored: RunRecord, table: str
) -> None:
    t = f"forecasting.{table}"
    for statement in (f"UPDATE {t} SET tenant_id = tenant_id", f"DELETE FROM {t}",
                      f"TRUNCATE {t}"):  # fmt: skip
        error = refused(app_engine, shop["tenant"], lambda c, s=statement: c.execute(text(s)))
        assert "permission denied" in error
    assert load(app_engine, shop["tenant"], stored.id) == stored


@pytest.mark.invariant("I-F6")
@pytest.mark.parametrize("table", TABLES)
def test_even_the_schema_owner_cannot_change_stored_forecasts(
    migrator_engine: Engine, app_engine: Engine, shop: dict[str, Any], stored: RunRecord,
    table: str,
) -> None:  # fmt: skip
    """The append-only trigger holds for the migration role too, which owns the tables, and a
    TRUNCATE ... CASCADE is refused for every table it would reach."""
    t = f"forecasting.{table}"
    for statement in (f"UPDATE {t} SET tenant_id = tenant_id", f"DELETE FROM {t}",
                      f"TRUNCATE {t} CASCADE"):  # fmt: skip
        with pytest.raises(DBAPIError) as caught, migrator_engine.begin() as conn:
            conn.execute(text(statement))
        assert "append-only" in str(caught.value.orig)
    assert load(app_engine, shop["tenant"], stored.id) == stored


def with_first_point(record: RunRecord, **changes: Any) -> RunRecord:
    """The run with one value of its first point changed. Record validation checks structure
    only, so the database is the one that must refuse a bad value."""
    first = record.series[0]
    point = replace(first.points[0], **changes)
    series0 = replace(first, points=(point, *first.points[1:]))
    return replace(record, series=(series0, *record.series[1:]))


QUANTILES = (0, 0, 0, 1, 2, 3, 5, 6, 9)


def bad_quantiles(index: int, value: str) -> tuple[Decimal, ...]:
    values = [Decimal(q) for q in QUANTILES]
    values[index] = Decimal(value)
    return tuple(values)


@pytest.mark.invariant("I-F2")
@pytest.mark.invariant("I-F3")
@pytest.mark.invariant("I-F9")
@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"quantiles": bad_quantiles(4, "7")}, "ck_quantiles_ordered"),  # q50 above q75
        ({"quantiles": bad_quantiles(0, "-1")}, "ck_quantiles_ordered"),  # negative
        ({"quantiles": bad_quantiles(3, "1.5")}, "ck_quantiles_whole"),  # discrete product
        ({"mean_base_qty": Decimal(-1)}, "mean_base_qty"),
        ({"horizon_step": 3}, "ck_forecast_point_step"),  # target date - origin is 1
    ],
)
def test_points_that_break_the_quantile_contract_are_refused_by_the_database(
    app_engine: Engine, shop: dict[str, Any], changes: dict[str, Any], rule: str
) -> None:
    record = with_first_point(full_run(shop), **changes)
    repo = SqlForecastRunRepository
    error = refused(
        app_engine, shop["tenant"], lambda c: repo(c, shop["tenant"])._write_unchecked(record)
    )
    assert rule in error
    assert load(app_engine, shop["tenant"], record.id) is None


def forced[T](obj: T, **changes: Any) -> T:
    """A copy with fields changed WITHOUT the record's own validation, so the test reaches the
    database's rules. Only for tests."""
    clone = copy.copy(obj)
    for name, value in changes.items():
        object.__setattr__(clone, name, value)
    return clone


def forced_first_series(record: RunRecord, **changes: Any) -> RunRecord:
    return forced(record, series=(forced(record.series[0], **changes), *record.series[1:]))


class RawEntry:
    """A chain entry with any status text, to reach the database check directly."""

    def __init__(self, model_id: str, status: str) -> None:
        self._d = {"model_id": model_id, "version": "1", "status": status, "reasons": []}

    def as_dict(self) -> dict[str, Any]:
        return self._d


def insert_refused(engine: Engine, tenant: UUID, record: RunRecord) -> str:
    """Write without the Python validation, so the database is the one that must refuse."""
    repo = SqlForecastRunRepository
    return refused(engine, tenant, lambda c: repo(c, tenant)._write_unchecked(record))


@pytest.mark.parametrize(
    "bad_chain",
    [
        chain(("tsb_empirical", SELECTED, ()), ("historical_mean", SELECTED, ())),  # two selected
        chain(
            ("historical_mean", NOT_TRIED, ()), ("tsb_empirical", SELECTED, ())
        ),  # not_tried first
        chain(("historical_mean", SELECTED, ())),  # the selected model is not the series' model
        chain(
            ("tsb_empirical", INELIGIBLE, ()), ("historical_mean", INELIGIBLE, ())
        ),  # none selected
        chain(("tsb_empirical", SELECTED, ()), ("tsb_empirical", NOT_TRIED, ())),  # repeated
        (RawEntry("tsb_empirical", "selected"), RawEntry("historical_mean", "maybe")),
    ],
    ids=["two_selected", "not_tried_first", "wrong_model", "none_selected", "repeated", "unknown"],
)
def test_the_database_refuses_a_fallback_chain_that_breaks_its_semantics(
    app_engine: Engine, shop: dict[str, Any], bad_chain: Any
) -> None:
    record = forced_first_series(full_run(shop), fallback_chain=bad_chain)
    assert "ck_forecast_series_chain" in insert_refused(app_engine, shop["tenant"], record)


def test_the_requested_model_must_be_one_of_the_candidates_recorded(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    record = forced_first_series(full_run(shop), requested_model="negbin")
    assert "ck_forecast_series_chain" in insert_refused(app_engine, shop["tenant"], record)


def test_the_policy_in_the_config_must_be_the_policy_named_on_the_run(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    good = full_run(shop)
    renamed = forced(good, config={**good.config, "policy": {**good.config["policy"],
                                                            "policy_id": "rule_v1"}})  # fmt: skip
    assert "ck_forecast_run_policy_in_config" in insert_refused(app_engine, shop["tenant"], renamed)
    status = forced(good, status="completed")  # one product was not produced
    assert "ck_forecast_run_status" in insert_refused(app_engine, shop["tenant"], status)


@pytest.mark.invariant("I-F21")
def test_no_point_or_window_can_belong_to_a_series_that_was_not_produced(
    app_engine: Engine, shop: dict[str, Any], stored: RunRecord
) -> None:
    not_produced = next(s for s in stored.series if s.outcome == "not_produced")
    no_windows = stored.series[1]  # produced, windows_unavailable_reason set
    assert no_windows.windows_unavailable_reason == "no_joint_distribution"
    p, w = forecast_point.c, forecast_window.c
    source_point = (p.forecast_id == stored.series[0].id) & (
        p.target_date == stored.series[0].points[0].target_date
    )
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_point, source_point, forecast_id=not_produced.id))  # fmt: skip
    assert "fk_forecast_point_series" in error
    source_window = (w.forecast_id == stored.series[0].id) & (w.window_days == 1)
    for target in (not_produced.id, no_windows.id):
        error = refused(app_engine, shop["tenant"], lambda c, t=target: copy_row(
            c, forecast_window, source_window, forecast_id=t))  # fmt: skip
        assert "fk_forecast_window_series" in error


def test_window_rows_need_at_least_ten_thousand_paths_and_a_stated_dependence(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    good = full_run(shop)
    first = good.series[0]
    few = forced(first.windows[0], mc_paths=999)
    record = forced(
        good, series=(forced(first, windows=(few, *first.windows[1:])), *good.series[1:])
    )
    assert "mc_paths" in insert_refused(app_engine, shop["tenant"], record)


@pytest.mark.invariant("I-F15")
def test_every_stored_series_is_labelled_estimated(
    app_engine: Engine, api: Api, shop: dict[str, Any], stored: RunRecord
) -> None:
    extra = UUID(api.product("SKU-EXTRA"))
    s = forecast_series.c
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_series, s.id == stored.series[2].id,
        id=uuid4(), product_id=extra, position=99, value_kind="observed"))  # fmt: skip
    assert "value_kind" in error


@pytest.mark.invariant("I-F18")
@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda r: forced(r, series_requested=4), "primary series do not match"),
        (lambda r: forced(r, series=r.series[:-1]), "baseline rows must match"),
        (
            lambda r: forced_first_series(r, points=r.series[0].points[:-1]),
            "one point per horizon day",
        ),
        (
            lambda r: forced_first_series(r, windows=r.series[0].windows[:-1]),
            "one window per horizon day",
        ),
    ],
    ids=["missing_primary", "missing_baseline", "missing_point", "missing_window"],
)
def test_an_incomplete_run_is_refused_when_the_transaction_commits(
    app_engine: Engine, shop: dict[str, Any], change: Any, problem: str
) -> None:
    record = change(full_run(shop))
    assert problem in insert_refused(app_engine, shop["tenant"], record)
    assert load(app_engine, shop["tenant"], record.id) is None  # nothing partial is left


@pytest.mark.invariant("I-F18")
def test_a_committed_run_cannot_gain_a_series_later(
    app_engine: Engine, api: Api, shop: dict[str, Any], stored: RunRecord
) -> None:
    extra = UUID(api.product("SKU-LATE"))
    late = stored.series[2]  # a not-produced primary: no points needed
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_series, forecast_series.c.id == late.id,
        id=uuid4(), product_id=extra, position=99))  # fmt: skip
    assert "primary series do not match" in error
    assert load(app_engine, shop["tenant"], stored.id) == stored


def test_another_tenant_sees_nothing_and_cannot_write_against_this_tenants_store(
    app_engine: Engine, shop: dict[str, Any], stored: RunRecord
) -> None:
    other = create_tenant(app_engine, "Other synthetic tenant", FixedClock(T0))
    with tx(app_engine, other) as conn:
        repo = SqlForecastRunRepository(conn, other)
        assert repo.get_run(stored.id) is None
        assert repo.find_run_by_client_request(stored.client_request_id) is None
        for table in TABLES:
            count = conn.execute(text(f"SELECT count(*) FROM forecasting.{table}")).scalar()
            assert count == 0, table  # Row-Level Security, not only the repository's filter
    theirs = full_run(shop)  # references the first tenant's store and products
    assert "fk_forecast_run_store" in insert_refused(app_engine, other, theirs)


def test_rows_cannot_be_written_under_a_tenant_other_than_the_session_tenant(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    other = create_tenant(app_engine, "Other synthetic tenant", FixedClock(T0))
    record = full_run(shop)
    # the session is the other tenant; the rows say the first tenant
    first = SqlForecastRunRepository
    error = refused(app_engine, other, lambda c: first(c, shop["tenant"])._write_unchecked(record))
    assert "row-level security" in error


# ---------------------------------------------------------------- task 18 review: NULL holes
GOOD_ENTRY = {"model_id": "tsb_empirical", "version": "1", "status": "ineligible", "reasons": []}


def drop(d: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in d.items() if k != key}


@pytest.mark.parametrize(
    "entry",
    [
        drop(GOOD_ENTRY, "status"),
        GOOD_ENTRY | {"status": None},
        GOOD_ENTRY | {"status": "maybe"},
        GOOD_ENTRY | {"status": 3},
        drop(GOOD_ENTRY, "model_id"),
        GOOD_ENTRY | {"model_id": None},
        drop(GOOD_ENTRY, "version"),
        drop(GOOD_ENTRY, "reasons"),
        GOOD_ENTRY | {"reasons": [None]},
        GOOD_ENTRY | {"reasons": [1]},
        "not an object",
    ],
    ids=[
        "missing_status", "null_status", "unknown_status", "numeric_status", "missing_model_id",
        "null_model_id", "missing_version", "missing_reasons", "null_reason", "numeric_reason",
        "entry_not_object",
    ],
)  # fmt: skip
def test_a_not_produced_series_with_a_malformed_chain_entry_is_refused_by_raw_sql(
    app_engine: Engine, api: Api, shop: dict[str, Any], stored: RunRecord, entry: Any
) -> None:
    """The case 0006 let through: for a not-produced series no entry is selected, so a NULL
    status test used to fall through every branch and the chain passed."""
    not_produced = stored.series[2]
    assert not_produced.outcome == "not_produced"
    chain_json = [entry, {**GOOD_ENTRY, "model_id": "historical_mean"}]
    extra = UUID(api.product(f"SKU-{uuid4().hex[:8]}"))
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_series, forecast_series.c.id == not_produced.id,
        id=uuid4(), product_id=extra, position=90, fallback_chain=chain_json))  # fmt: skip
    assert "ck_forecast_series_chain" in error


def test_the_same_raw_sql_copy_with_a_well_formed_chain_reaches_the_commit_check(
    app_engine: Engine, api: Api, shop: dict[str, Any], stored: RunRecord
) -> None:
    """Control for the test above: a valid chain passes the row CHECK, so the copy is refused
    only by completeness at commit (the run would gain a series)."""
    not_produced = stored.series[2]
    extra = UUID(api.product("SKU-CONTROL"))
    chain_json = [GOOD_ENTRY, {**GOOD_ENTRY, "model_id": "historical_mean"}]
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_series, forecast_series.c.id == not_produced.id,
        id=uuid4(), product_id=extra, position=91, fallback_chain=chain_json))  # fmt: skip
    assert "ck_forecast_series_chain" not in error
    assert "primary series do not match" in error


@pytest.mark.parametrize(
    "config",
    [
        {},
        None,  # stored as JSON null
        {"model": {}},
        {"policy": None},
        {"policy": "test_tsb_first"},
        "policy",
    ],
    ids=["empty_object", "json_null", "no_policy", "null_policy", "policy_not_object", "string"],
)
def test_a_run_without_a_policy_definition_is_refused_by_raw_sql(
    app_engine: Engine, shop: dict[str, Any], stored: RunRecord, config: Any
) -> None:
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_run, forecast_run.c.id == stored.id,
        id=uuid4(), client_request_id=uuid4(), config=config))  # fmt: skip
    assert "ck_forecast_run_policy_in_config" in error


@pytest.mark.parametrize(
    "change",
    [
        lambda p: drop(p, "version"),
        lambda p: drop(p, "policy_id"),
        lambda p: p | {"version": None},
        lambda p: p | {"policy_id": 1},
        lambda p: p | {"version": "2"},
        lambda p: drop(p, "primary_candidates"),
        lambda p: drop(p, "baseline_candidates"),
        lambda p: p | {"primary_candidates": []},
        lambda p: p | {"primary_candidates": ["tsb_empirical", None]},
        lambda p: p | {"baseline_candidates": "historical_mean"},
    ],
    ids=[
        "missing_version", "missing_policy_id", "null_version", "numeric_policy_id",
        "other_version", "missing_primary_list", "missing_baseline_list", "empty_primary_list",
        "null_candidate", "list_not_array",
    ],
)  # fmt: skip
def test_a_policy_definition_that_is_incomplete_or_not_this_runs_is_refused(
    app_engine: Engine, shop: dict[str, Any], stored: RunRecord, change: Any
) -> None:
    config = stored.config | {"policy": change(dict(stored.config["policy"]))}
    error = refused(app_engine, shop["tenant"], lambda c: copy_row(
        c, forecast_run, forecast_run.c.id == stored.id,
        id=uuid4(), client_request_id=uuid4(), config=config))  # fmt: skip
    assert "ck_forecast_run_policy_in_config" in error


def test_the_correct_policy_definition_is_accepted(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    """Control: the same CHECK accepts a complete definition naming the run's policy."""
    record = full_run(shop)
    store(app_engine, shop["tenant"], record)
    assert load(app_engine, shop["tenant"], record.id) == record


def test_model_params_are_never_stored_as_json_null(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    record = forced_first_series(full_run(shop), model_params=JSON.NULL)
    assert "ck_forecast_series_params" in insert_refused(app_engine, shop["tenant"], record)


# ---------------------------------------------------------------- task 18 review: chain order
def reordered_primary(record: RunRecord) -> RunRecord:
    """Product b's primary chain recorded as historical_mean, tsb_empirical: the same set as
    the policy's candidates, in the wrong order."""
    b = record.series[1]
    swapped = chain(("historical_mean", SELECTED, ()), ("tsb_empirical", NOT_TRIED, ()))
    return forced(record, series=(record.series[0], forced(b, fallback_chain=swapped),
                                  *record.series[2:]))  # fmt: skip


def test_a_chain_in_the_wrong_order_is_refused_before_any_sql(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    record = reordered_primary(full_run(shop))
    with pytest.raises(InvalidRecord, match="in order"), tx(app_engine, shop["tenant"]) as conn:
        SqlForecastRunRepository(conn, shop["tenant"]).insert_run(record)
    assert load(app_engine, shop["tenant"], record.id) is None


def test_a_chain_in_the_wrong_order_is_refused_by_the_database_at_commit(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    record = reordered_primary(full_run(shop))
    error = insert_refused(app_engine, shop["tenant"], record)
    assert "candidates in order" in error
    assert load(app_engine, shop["tenant"], record.id) is None


def test_a_baseline_chain_is_checked_against_the_baseline_candidates(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    good = full_run(shop)
    baseline = good.series[3]
    assert baseline.role == "baseline"
    primary_order = chain(("tsb_empirical", NOT_APPLICABLE, ("test",)),
                          ("historical_mean", SELECTED, ()))  # fmt: skip
    record = forced(good, series=(*good.series[:3], forced(baseline, fallback_chain=primary_order),
                                  good.series[4]))  # fmt: skip
    assert "candidates in order" in insert_refused(app_engine, shop["tenant"], record)


# ---------------------------------------------------------------- task 19: 0008 rules
def gated_chain(reason: str) -> tuple[Any, ...]:
    return chain(
        *((m, NOT_EVALUATED, (f"gate:{reason}",)) for m in TEST_TSB_FIRST.primary_candidates)
    )


def with_third(record: RunRecord, **changes: Any) -> RunRecord:
    """Replace the not-produced primary (third series) through the record's own validation."""
    third = replace(record.series[2], **changes)
    return replace(record, series=(*record.series[:2], third, *record.series[3:]))


def test_a_series_refused_at_g0_is_stored_without_input_summary_exposure_or_class(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    record = with_third(full_run(shop), reason_code="unsupported_input",
                        fallback_chain=gated_chain("unsupported_input"), input_sha256=None,
                        data_summary=None, exposure=None, series_class=None)  # fmt: skip
    store(app_engine, shop["tenant"], record)
    stored = load(app_engine, shop["tenant"], record.id)
    assert stored == record
    assert stored is not None
    g0 = stored.series[2]
    assert (g0.input_sha256, g0.data_summary, g0.exposure, g0.series_class) == (None,) * 4


def test_a_series_refused_by_another_gate_keeps_its_input_and_is_not_evaluated(
    app_engine: Engine, shop: dict[str, Any]
) -> None:
    record = with_third(full_run(shop), reason_code="cold_start",
                        fallback_chain=gated_chain("cold_start"))  # fmt: skip
    store(app_engine, shop["tenant"], record)
    assert load(app_engine, shop["tenant"], record.id) == record


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        # a gate reason whose chain says the models were asked
        ({"reason_code": "stale_history"}, "ck_forecast_series_gate"),
        # not_evaluated, but the reason says a model was found ineligible
        ({"fallback_chain": gated_chain("cold_start")}, "ck_forecast_series_gate"),
        # only part of the chain not_evaluated
        ({"fallback_chain": chain(("tsb_empirical", NOT_EVALUATED, ()),
                                  ("historical_mean", INELIGIBLE, ()))},
         "ck_forecast_series_chain"),
        # no input hash, but not refused at G0
        ({"input_sha256": None, "data_summary": None, "exposure": None, "series_class": None},
         "ck_forecast_series_unbuilt"),
        # G0, but only some of the unbuilt fields are missing
        ({"reason_code": "unsupported_input", "fallback_chain": gated_chain("unsupported_input"),
          "input_sha256": None}, "ck_forecast_series_unbuilt"),
    ],
    ids=["gate_reason_models_asked", "not_evaluated_but_ineligible", "partly_not_evaluated",
         "missing_input_not_g0", "g0_partly_unbuilt"],
)  # fmt: skip
def test_the_database_keeps_gate_refusals_ineligibility_and_unbuilt_series_apart(
    app_engine: Engine, shop: dict[str, Any], changes: dict[str, Any], rule: str
) -> None:
    good = full_run(shop)
    record = forced(good, series=(*good.series[:2], forced(good.series[2], **changes),
                                  *good.series[3:]))  # fmt: skip
    assert rule in insert_refused(app_engine, shop["tenant"], record)
