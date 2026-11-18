"""Knowledge time and ``as_of`` semantics under concurrency (I-D11, ADR 0004).

Chosen semantics: ``as_of`` is a *logical ingestion time*. A batch is part of the record
as known at K when its ``recorded_at <= K``. ``recorded_at`` is stamped by the injected
clock while the commit holds the store's exclusive lock, so it is earlier than the moment
the rows become visible (the end of the transaction). A reader therefore takes the shared
lock first and waits; after the wait it sees every batch stamped at or before its K.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from memreda.app import ingestion_unit_of_work
from memreda.application.ingestion import DailySalesResult, IngestionService
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.decimal import decimal_str
from memreda.core.errors import DomainError, TransactionConflict
from memreda.core.identity import Actor, Role
from memreda.ingestion.api import DailySalesStatus
from memreda.ingestion.persistence.object_store import FilesystemObjectStore
from memreda.ingestion.persistence.repository import SqlIngestionRepository
from tests.factories import T0, actor
from tests.fixtures.synthetic.builders import DAILY_HEADER, csv_bytes, daily_profile
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api

MICRO = timedelta(microseconds=1)
DAY = date(2026, 2, 1)


class RewindableClock(FixedClock):
    """A fixed clock that tests can also move backwards (to model a clock step)."""

    def rewind(self, delta: timedelta) -> None:
        self._instant -= delta


@pytest.fixture
def clock() -> RewindableClock:
    return RewindableClock(T0)


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=8) as executor:
        yield executor


@pytest.fixture
def analyst(tenant_id: UUID) -> Actor:
    return actor(tenant_id=tenant_id, roles=(Role.ANALYST,), subject="analyst@synthetic.test")


@pytest.fixture
def service(client: TestClient) -> IngestionService:
    svc: IngestionService = client.app.state.ingestion  # type: ignore[attr-defined]
    return svc


@pytest.fixture
def shop(api: Api) -> dict[str, str]:
    return {
        "store": api.store(),
        "other_store": api.store("ABUJA-01"),
        "rice": api.product("RICE-KG", base_unit="kg"),
        "profile": api.profile(daily_profile(), "pos-daily"),
    }


def staged_batch(api: Api, shop: dict[str, str], day: str, qty: str, run: int = 1) -> str:
    """Upload and validate one synthetic daily row; return the batch id."""
    batch = api.upload(
        shop["store"], shop["profile"], csv_bytes(DAILY_HEADER, [(day, "RICE-KG", qty, "", "")])
    )
    validated = api.validate(batch["id"])
    assert (validated["state"], validated["latest_run"]) == ("validated", run)
    return str(batch["id"])


class BlockedCommit:
    """Runs ``commit`` in a thread and pauses it after its rows are inserted, while it
    still holds the store's exclusive lock and has already stamped ``recorded_at``."""

    def __init__(
        self,
        service: IngestionService,
        who: Actor,
        batch_id: str,
        pool: ThreadPoolExecutor,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.recorded_at: datetime | None = None
        original = SqlIngestionRepository.add_sales

        def paused(repo: SqlIngestionRepository, batch: Any, rows: Any, at: datetime) -> None:
            original(repo, batch, rows, at)
            self.recorded_at = at
            self.entered.set()
            assert self.release.wait(30), "test never released the commit"

        monkeypatch.setattr(SqlIngestionRepository, "add_sales", paused)
        self.future: Future[Any] = pool.submit(
            lambda: service.commit(who, UUID(batch_id), 1, accept_partial=False, coverage=None)
        )
        assert self.entered.wait(30), "commit never reached the paused point"

    def finish(self) -> Any:
        self.release.set()
        return self.future.result(timeout=30)


def read(
    service: IngestionService,
    who: Actor,
    shop: dict[str, str],
    as_of: datetime | None,
    store: str | None = None,
) -> DailySalesResult:
    return service.daily_sales(
        who, UUID(store or shop["store"]), [UUID(shop["rice"])], DAY, DAY, as_of
    )


def status(result: DailySalesResult) -> tuple[DailySalesStatus, str | None]:
    [entry] = result.entries
    qty = None if entry.quantity_base_qty is None else decimal_str(entry.quantity_base_qty)
    return entry.status, qty


# ---------------------------------------------------------------- the concurrent read


@pytest.mark.invariant("I-D11")
def test_a_read_started_during_a_commit_waits_then_sees_exactly_what_as_of_selects(
    api: Api,
    service: IngestionService,
    shop: dict[str, str],
    analyst: Actor,
    clock: RewindableClock,
    pool: ThreadPoolExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch_id = staged_batch(api, shop, "01/02/2026", "4")
    commit = BlockedCommit(service, analyst, batch_id, pool, monkeypatch)
    assert commit.recorded_at is not None
    stamped = commit.recorded_at  # logical ingestion time, assigned under the exclusive lock
    clock.advance(timedelta(seconds=60))  # the readers' clock is now well past `stamped`

    inside = stamped + timedelta(seconds=30)  # K after the commit was stamped
    before = stamped - MICRO  # K just before it was stamped
    readers = {
        "inside": pool.submit(lambda: read(service, analyst, shop, inside)),
        "before": pool.submit(lambda: read(service, analyst, shop, before)),
        "default": pool.submit(lambda: read(service, analyst, shop, None)),
    }
    time.sleep(0.6)
    assert not any(f.done() for f in readers.values()), "readers must wait for the exclusive lock"
    assert not commit.future.done()

    # A different store has its own lock: its reader is not delayed by this commit.
    started = time.perf_counter()
    other = read(service, analyst, shop, inside, store=shop["other_store"])
    assert time.perf_counter() - started < 2.0
    assert status(other)[0] is DailySalesStatus.MISSING
    assert not any(f.done() for f in readers.values())

    committed = commit.finish()
    assert committed.batch.committed_at == stamped
    results = {name: f.result(timeout=30) for name, f in readers.items()}

    # The rows became visible after `stamped`, but the answer for K is defined by recorded_at:
    assert status(results["inside"]) == (DailySalesStatus.OBSERVED, "4")  # waited, saw the commit
    assert status(results["before"]) == (DailySalesStatus.MISSING, None)  # stamped after K
    assert status(results["default"]) == (DailySalesStatus.OBSERVED, "4")
    [entry] = results["inside"].entries
    assert entry.batch_ids == (UUID(batch_id),)

    # Stability: asking again, any time later, gives the same answers (I-D11).
    clock.advance(timedelta(seconds=5))
    assert status(read(service, analyst, shop, inside)) == status(results["inside"])
    assert status(read(service, analyst, shop, before)) == status(results["before"])
    assert read(service, analyst, shop, results["default"].as_of).entries == (
        results["default"].entries
    )


@pytest.mark.invariant("I-D11")
def test_a_reader_that_cannot_get_the_lock_in_time_fails_retryably_with_no_partial_answer(
    api: Api,
    service: IngestionService,
    shop: dict[str, str],
    analyst: Actor,
    clock: RewindableClock,
    pool: ThreadPoolExecutor,
    monkeypatch: pytest.MonkeyPatch,
    app_engine: Engine,
    db_settings: Settings,
    tmp_path: Path,
) -> None:
    impatient = IngestionService(
        ingestion_unit_of_work(
            Settings(env="test", db_name=db_settings.db_name, db_lock_timeout_ms=200),
            app_engine,
            FilesystemObjectStore(tmp_path / "objects"),
        ),
        clock,
        service.limits,
    )
    batch_id = staged_batch(api, shop, "01/02/2026", "4")
    commit = BlockedCommit(service, analyst, batch_id, pool, monkeypatch)
    assert commit.recorded_at is not None
    clock.advance(timedelta(seconds=60))
    k = commit.recorded_at + timedelta(seconds=30)

    started = time.perf_counter()
    with pytest.raises(TransactionConflict) as info:
        read(impatient, analyst, shop, k)
    assert time.perf_counter() - started < 5.0
    assert (info.value.status, info.value.extensions["retryable"]) == (409, True)
    assert info.value.extensions["reason"] == "lock_not_available"
    assert not commit.future.done()  # the commit was unaffected by the failed read

    commit.finish()
    assert status(read(impatient, analyst, shop, k)) == (DailySalesStatus.OBSERVED, "4")


# ---------------------------------------------------------------- strictness of as_of


def test_as_of_must_be_strictly_earlier_than_the_current_time(
    api: Api, service: IngestionService, shop: dict[str, str], analyst: Actor, clock: FixedClock
) -> None:
    """A commit that starts after this read is stamped at or after `now`; keeping K below
    `now` guarantees such a commit can never change the answer for K."""
    now = clock.now()
    for bad in (now, now + timedelta(days=1)):
        with pytest.raises(DomainError) as info:
            read(service, analyst, shop, bad)
        assert info.value.code == "as_of_in_future"
    assert status(read(service, analyst, shop, now - MICRO))[0] is DailySalesStatus.MISSING
    # Omitted as_of means "the latest instant before now", and the response says which.
    assert read(service, analyst, shop, None).as_of == now - MICRO


@pytest.mark.invariant("I-D11")
def test_repeated_queries_with_the_same_as_of_are_stable_across_later_commits_and_retractions(
    api: Api, shop: dict[str, str]
) -> None:
    first = api.ingest(
        shop["store"],
        shop["profile"],
        csv_bytes(DAILY_HEADER, [("01/02/2026", "RICE-KG", "4", "", "")]),
    )
    params = {
        "store_id": shop["store"],
        "product_id": [shop["rice"]],
        "from": "2026-02-01",
        "to": "2026-02-02",
    }
    snapshot = api.get("/api/v1/daily-sales", params=params)
    k = snapshot["as_of"]
    assert {e["status"] for e in snapshot["entries"]} == {"observed", "missing"}

    api.ingest(
        shop["store"],
        shop["profile"],
        csv_bytes(DAILY_HEADER, [("02/02/2026", "RICE-KG", "7", "", "")]),
    )
    api.post(
        f"/api/v1/import-batches/{first['batch']['id']}/retract",
        {"reason": "Synthetic correction"},
        expect=200,
    )

    again = api.get("/api/v1/daily-sales", params={**params, "as_of": k})
    assert again["as_of"] == k
    assert again["entries"] == snapshot["entries"]
    now_view = api.get("/api/v1/daily-sales", params=params)
    assert now_view["entries"] != snapshot["entries"]  # present knowledge did change


# ---------------------------------------------------------------- knowledge time ordering


@pytest.mark.invariant("I-D11")
def test_knowledge_times_are_strictly_increasing_even_when_the_clock_does_not_move(
    api: Api,
    service: IngestionService,
    shop: dict[str, str],
    analyst: Actor,
    clock: RewindableClock,
    app_engine: Engine,
    tenant_id: UUID,
) -> None:
    first = staged_batch(api, shop, "01/02/2026", "1")
    second = staged_batch(api, shop, "02/02/2026", "2")
    frozen = clock.now()  # no clock movement from here until the reads
    r1 = service.commit(analyst, UUID(first), 1, accept_partial=False, coverage=None)
    r2 = service.commit(analyst, UUID(second), 1, accept_partial=False, coverage=None)
    assert r1.batch.committed_at == frozen
    assert r2.batch.committed_at == frozen + MICRO
    service.retract(analyst, UUID(first), "Synthetic retraction")
    with app_engine.connect() as conn, conn.begin():
        set_tenant(conn, tenant_id)
        retracted_at = conn.execute(
            text("SELECT recorded_at FROM ingestion.batch_retraction WHERE batch_id = :b"),
            {"b": first},
        ).scalar_one()
    assert retracted_at == frozen + 2 * MICRO

    clock.advance(timedelta(hours=1))
    both = [UUID(shop["rice"])]

    def view(k: datetime) -> list[DailySalesStatus]:
        result = service.daily_sales(
            analyst, UUID(shop["store"]), both, DAY, DAY + timedelta(days=1), k
        )
        return [e.status for e in result.entries]

    obs, miss = DailySalesStatus.OBSERVED, DailySalesStatus.MISSING
    assert view(frozen - MICRO) == [miss, miss]
    assert view(frozen) == [obs, miss]  # only the first batch is known
    assert view(frozen + MICRO) == [obs, obs]  # both
    assert view(frozen + 2 * MICRO) == [miss, obs]  # the first is retracted


@pytest.mark.invariant("I-D11")
def test_a_clock_that_steps_backwards_cannot_reorder_knowledge_time(
    api: Api,
    service: IngestionService,
    shop: dict[str, str],
    analyst: Actor,
    clock: RewindableClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first = staged_batch(api, shop, "01/02/2026", "1")
    second = staged_batch(api, shop, "02/02/2026", "2")
    r1 = service.commit(analyst, UUID(first), 1, accept_partial=False, coverage=None)
    clock.rewind(timedelta(minutes=30))  # e.g. an NTP step
    with caplog.at_level(logging.WARNING, logger="memreda.ingestion"):
        r2 = service.commit(analyst, UUID(second), 1, accept_partial=False, coverage=None)
    assert r1.batch.committed_at is not None
    assert r2.batch.committed_at == r1.batch.committed_at + MICRO
    assert "clock is behind" in caplog.text
    clock.advance(timedelta(hours=2))
    seen = service.daily_sales(
        analyst,
        UUID(shop["store"]),
        [UUID(shop["rice"])],
        DAY,
        DAY + timedelta(days=1),
        r1.batch.committed_at,
    )
    assert [e.status for e in seen.entries] == [DailySalesStatus.OBSERVED, DailySalesStatus.MISSING]
