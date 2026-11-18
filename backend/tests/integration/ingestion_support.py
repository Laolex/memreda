"""HTTP helpers for catalog and ingestion integration tests (synthetic data only)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import SecretStr
from sqlalchemy import Engine, text

from memreda.app import create_app
from memreda.core.clock import FixedClock
from memreda.core.config import Settings
from memreda.core.identity import Role
from tests.factories import DEV_SECRET, T0, dev_token


class Api:
    """A tenant-scoped API client. The clock advances one second per request so
    each commit has a distinct, increasing knowledge time."""

    def __init__(
        self,
        client: TestClient,
        clock: FixedClock,
        tenant_id: UUID,
        roles: tuple[Role, ...] = (Role.ANALYST,),
    ) -> None:
        self.client = client
        self.clock = clock
        self.tenant_id = tenant_id
        self.headers = {
            "Authorization": dev_token(
                tenant_id=tenant_id,
                sub="analyst@synthetic.test",
                roles=roles,
                expires_at=T0 + timedelta(days=3650),
            )
        }

    def call(self, method: str, url: str, *, expect: int | None = None, **kw: Any) -> Response:
        self.clock.advance(timedelta(seconds=1))
        headers = {**self.headers, **kw.pop("headers", {})}
        response = self.client.request(method, url, headers=headers, **kw)
        if expect is not None:
            assert response.status_code == expect, response.text
        return response

    def post(self, url: str, json: Any = None, expect: int | None = 201, **kw: Any) -> Any:
        return self.call("POST", url, json=json, expect=expect, **kw).json()

    def get(self, url: str, expect: int | None = 200, **kw: Any) -> Any:
        return self.call("GET", url, expect=expect, **kw).json()

    # ---------------------------------------------------------------- catalog
    def store(self, code: str = "LAGOS-01", tz: str = "Africa/Lagos") -> str:
        return str(
            self.post("/api/v1/stores", {"code": code, "name": f"Store {code}", "timezone": tz})[
                "id"
            ]
        )

    def product(self, sku: str, base_unit: str = "each", aliases: tuple[str, ...] = ()) -> str:
        pid = str(
            self.post(
                "/api/v1/products", {"sku": sku, "name": f"Product {sku}", "base_unit": base_unit}
            )["id"]
        )
        for value in aliases:
            self.post(
                f"/api/v1/products/{pid}/aliases",
                {"source_system": "synthetic-pos", "kind": "code", "value": value},
            )
        return pid

    def conversion(self, product_id: str, unit: str, factor: str) -> None:
        self.post(
            f"/api/v1/products/{product_id}/unit-conversions", {"unit": unit, "factor": factor}
        )

    # ---------------------------------------------------------------- ingestion
    def profile(self, spec: dict[str, Any], name: str = "synthetic") -> str:
        return str(self.post("/api/v1/mapping-profiles", {"name": name, "spec": spec})["id"])

    def upload(
        self,
        store_id: str,
        profile_id: str,
        content: bytes,
        *,
        expect: int = 201,
        filename: str = "synthetic_upload.csv",
    ) -> Any:
        return self.call(
            "POST",
            "/api/v1/import-batches",
            params={"store_id": store_id, "profile_id": profile_id},
            content=content,
            headers={"Content-Type": "text/csv", "X-Original-Filename": filename},
            expect=expect,
        ).json()

    def validate(self, batch_id: str, expect: int = 200) -> Any:
        return self.post(f"/api/v1/import-batches/{batch_id}/validate", expect=expect)

    def commit(
        self,
        batch_id: str,
        run: int = 1,
        *,
        accept_partial: bool = False,
        coverage: tuple[str, str] | None = None,
        expect: int = 200,
    ) -> Any:
        body: dict[str, Any] = {"validation_run": run, "accept_partial": accept_partial}
        if coverage:
            body["coverage"] = {"start_date": coverage[0], "end_date": coverage[1]}
        return self.post(f"/api/v1/import-batches/{batch_id}/commit", body, expect=expect)

    def ingest(
        self,
        store_id: str,
        profile_id: str,
        content: bytes,
        *,
        accept_partial: bool = False,
        coverage: tuple[str, str] | None = None,
    ) -> Any:
        batch = self.upload(store_id, profile_id, content)
        validated = self.validate(batch["id"])
        assert validated["state"] == "validated", validated
        return self.commit(
            batch["id"], validated["latest_run"], accept_partial=accept_partial, coverage=coverage
        )

    def issues(self, batch_id: str, **params: Any) -> list[dict[str, Any]]:
        page = self.get(f"/api/v1/import-batches/{batch_id}/issues", params=params)
        return list(page["issues"])

    def daily(
        self, store_id: str, product_ids: list[str], start: str, end: str, as_of: str | None = None
    ) -> dict[tuple[str, str], dict[str, Any]]:
        params: dict[str, Any] = {
            "store_id": store_id,
            "product_id": product_ids,
            "from": start,
            "to": end,
        }
        if as_of:
            params["as_of"] = as_of
        page = self.get("/api/v1/daily-sales", params=params)
        return {(e["product_id"], e["business_date"]): e for e in page["entries"]}


def count_rows(
    engine: Engine,
    tenant_id: UUID,
    table: str,
    *,
    batch_id: str | None = None,
    code: str | None = None,
) -> int:
    """Count a tenant's rows in ``ingestion.<table>`` (fixed table names only)."""
    sql = f"SELECT count(*) FROM ingestion.{table} WHERE true"
    params: dict[str, Any] = {}
    if batch_id:
        sql += " AND batch_id = :b"
        params["b"] = batch_id
    if code:
        sql += " AND code = :c"
        params["c"] = code
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)})
        return int(conn.execute(text(sql), params).scalar_one())


def stored_object(tmp_path: Path, tenant_id: UUID, content: bytes) -> Path:
    """Where the filesystem object store keeps ``content`` for a tenant."""
    import hashlib

    return tmp_path / "objects" / str(tenant_id) / hashlib.sha256(content).hexdigest()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def settings_overrides() -> dict[str, Any]:
    """Override in a test module to change application settings (limits, timeouts)."""
    return {}


@pytest.fixture
def client(
    db_settings: Settings,
    app_engine: Engine,
    clock: FixedClock,
    tmp_path: Path,
    settings_overrides: dict[str, Any],
) -> Iterator[TestClient]:
    settings = Settings(
        **{
            "env": "test",
            "db_name": db_settings.db_name,
            "dev_auth_enabled": True,
            "dev_auth_secret": SecretStr(DEV_SECRET),
            "object_store_path": tmp_path / "objects",
            **settings_overrides,
        }
    )
    app = create_app(settings, engine=app_engine, clock=clock)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def api(client: TestClient, clock: FixedClock, tenant_id: UUID) -> Api:
    return Api(client, clock, tenant_id)
