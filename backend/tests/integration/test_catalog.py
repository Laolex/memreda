"""Catalog over HTTP and PostgreSQL: ownership, uniqueness, collisions, isolation."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from memreda.core.clock import FixedClock
from memreda.core.identity import Role
from memreda.core.tenants import create_tenant
from tests.factories import T0
from tests.integration.conftest import set_tenant
from tests.integration.ingestion_support import Api


def _code(response_json: dict[str, object]) -> object:
    return response_json["code"]


def test_store_defaults_to_lagos_and_codes_are_unique(api: Api) -> None:
    store = api.post("/api/v1/stores", {"code": "IKEJA-1", "name": "Ikeja"})
    assert store["timezone"] == "Africa/Lagos"
    dup = api.post("/api/v1/stores", {"code": "IKEJA-1", "name": "Again"}, expect=409)
    assert _code(dup) == "duplicate_store_code"
    bad = api.post("/api/v1/stores", {"code": "X", "name": "X", "timezone": "WAT"}, expect=422)
    assert _code(bad) == "invalid_timezone"


def test_products_require_known_base_units_and_unique_skus(api: Api) -> None:
    api.product("MILK-400G")
    assert (
        _code(
            api.post(
                "/api/v1/products",
                {"sku": "MILK-400G", "name": "x", "base_unit": "each"},
                expect=409,
            )
        )
        == "duplicate_sku"
    )
    assert (
        _code(
            api.post(
                "/api/v1/products", {"sku": "Y", "name": "y", "base_unit": "crate"}, expect=422
            )
        )
        == "invalid_base_unit"
    )


def test_unit_conversions_are_explicit_exact_and_idempotent(api: Api) -> None:
    pid = api.product("MILK-400G")
    url = f"/api/v1/products/{pid}/unit-conversions"
    first = api.post(url, {"unit": "Carton", "factor": "24"})
    assert (first["unit"], first["factor"]) == ("carton", "24")
    assert api.post(url, {"unit": "CARTON", "factor": "24.0"})["factor"] == "24"
    assert _code(api.post(url, {"unit": "carton", "factor": "12"}, expect=409)) == (
        "conversion_conflict"
    )
    assert _code(api.post(url, {"unit": "each", "factor": "2"}, expect=422)) == (
        "base_unit_conversion_forbidden"
    )
    for factor in ("0", "-1", "1e2", "0.0000001"):
        assert _code(api.post(url, {"unit": "pack", "factor": factor}, expect=422)) == (
            "invalid_conversion_factor"
        )


def test_alias_normalization_collisions(api: Api) -> None:
    milk, rice = api.product("MILK-400G"), api.product("RICE-5KG")
    url = f"/api/v1/products/{milk}/aliases"
    created = api.post(
        url, {"source_system": "Synthetic-POS", "kind": "name", "value": "  Peak  MILK 400g "}
    )
    assert created["value_normalized"] == "peak milk 400g"
    assert created["source_system"] == "synthetic-pos"
    # Same normalized value for the same product: no-op (200), not a second alias.
    again = api.post(
        url,
        {"source_system": "synthetic-pos", "kind": "name", "value": "ＰＥＡＫ ＭＩＬＫ ４００ｇ"},
        expect=200,
    )
    assert again["id"] == created["id"]
    # Same normalized value for another product: refused, never silently re-pointed.
    clash = api.post(
        f"/api/v1/products/{rice}/aliases",
        {"source_system": "synthetic-pos", "kind": "name", "value": "peak milk 400G"},
        expect=409,
    )
    assert clash["code"] == "alias_conflict"
    assert clash["existing_product_id"] == milk
    # Different source system or kind is a different alias space.
    api.post(
        f"/api/v1/products/{rice}/aliases",
        {"source_system": "other-pos", "kind": "name", "value": "peak milk 400g"},
    )


def test_supplier_terms_cannot_overlap(api: Api) -> None:
    pid = api.product("MILK-400G")
    sid = api.post("/api/v1/suppliers", {"code": "SUP-1", "name": "Synthetic Supplies"})["id"]
    url = f"/api/v1/suppliers/{sid}/product-terms"
    base = {
        "product_id": pid,
        "pack_size_base_qty": "24",
        "moq_packs": 2,
        "unit_cost_minor": 960_000,
        "lead_time_days_min": 1,
        "lead_time_days_max": 3,
        "valid_from": "2026-01-01",
        "valid_to": "2026-01-31",
    }
    api.post(url, base)
    api.post(url, {**base, "valid_from": "2026-02-01", "valid_to": None})
    clash = api.post(
        url, {**base, "valid_from": "2026-03-01", "valid_to": "2026-03-31"}, expect=409
    )
    assert clash["code"] == "terms_overlap"
    assert (
        _code(
            api.post(
                url,
                {
                    **base,
                    "valid_from": "2025-01-01",
                    "valid_to": "2025-01-31",
                    "pack_size_base_qty": "1.5",
                },
                expect=422,
            )
        )
        == "invalid_pack_size"
    )
    assert len(api.get(url)) == 2


def test_database_rejects_overlapping_terms_even_without_the_service(
    app_engine: Engine, api: Api
) -> None:
    pid = api.product("MILK-400G")
    sid = api.post("/api/v1/suppliers", {"code": "SUP-1", "name": "Synthetic"})["id"]
    insert = text(
        "INSERT INTO catalog.supplier_product_terms (id, tenant_id, supplier_id, product_id,"
        " pack_size_base_qty, moq_packs, unit_cost_minor, currency, lead_time_days_min,"
        " lead_time_days_max, valid_from, valid_to, created_at) VALUES (:id, :t, :s, :p, 24, 1,"
        " 100, 'NGN', 1, 2, :f, NULL, :at)"
    )
    with app_engine.connect() as conn:
        trans = conn.begin()
        set_tenant(conn, api.tenant_id)
        conn.execute(
            insert,
            {"id": uuid4(), "t": api.tenant_id, "s": sid, "p": pid, "f": "2026-01-01", "at": T0},
        )
        with pytest.raises(IntegrityError) as info:
            conn.execute(
                insert,
                {
                    "id": uuid4(),
                    "t": api.tenant_id,
                    "s": sid,
                    "p": pid,
                    "f": "2027-01-01",
                    "at": T0,
                },
            )
        assert isinstance(info.value.orig, pg_errors.ExclusionViolation)
        trans.rollback()


def test_roles_are_enforced(client: TestClient, clock: FixedClock, tenant_id: UUID) -> None:
    viewer = Api(client, clock, tenant_id, roles=(Role.VIEWER,))
    assert viewer.post("/api/v1/stores", {"code": "X", "name": "X"}, expect=403)["code"] == (
        "insufficient_role"
    )
    assert viewer.get("/api/v1/stores") == []
    approver_only = Api(client, clock, tenant_id, roles=(Role.APPROVER,))
    approver_only.post(
        "/api/v1/products", {"sku": "A", "name": "A", "base_unit": "each"}, expect=403
    )


@pytest.mark.invariant("I-D3")
def test_tenants_cannot_see_or_reference_each_others_catalog(
    api: Api, client: TestClient, clock: FixedClock, app_engine: Engine
) -> None:
    store = api.store()
    pid = api.product("MILK-400G")
    other = Api(client, clock, create_tenant(app_engine, "Other synthetic", FixedClock(T0)))
    assert other.get("/api/v1/stores") == []
    assert other.get("/api/v1/products") == []
    assert other.get(f"/api/v1/stores/{store}", expect=404)["code"] == "store_not_found"
    assert other.post(
        f"/api/v1/products/{pid}/aliases",
        {"source_system": "s", "kind": "code", "value": "x"},
        expect=404,
    )
    other.post(
        "/api/v1/products",
        {"sku": "MILK-400G", "name": "Same SKU, other tenant", "base_unit": "each"},
    )


def test_composite_foreign_keys_block_cross_tenant_references(api: Api, app_engine: Engine) -> None:
    pid = api.product("MILK-400G")
    other = create_tenant(app_engine, "Other synthetic", FixedClock(T0))
    with app_engine.connect() as conn:
        set_tenant(conn, other)
        with pytest.raises(IntegrityError) as info:
            conn.execute(
                text(
                    "INSERT INTO catalog.product_alias (id, tenant_id, product_id,"
                    " source_system, kind, value_normalized, value_original, created_at)"
                    " VALUES (:id, :t, :p, 's', 'code', 'x', 'x', :at)"
                ),
                {"id": uuid4(), "t": other, "p": pid, "at": T0},
            )
        assert isinstance(info.value.orig, pg_errors.ForeignKeyViolation)


def test_unknown_tenant_cannot_create_catalog_rows(client: TestClient, clock: FixedClock) -> None:
    ghost = Api(client, clock, uuid4())
    response = ghost.post("/api/v1/stores", {"code": "X", "name": "X"}, expect=409)
    assert response["code"] == "referenced_entity_missing"


def test_catalog_rows_are_insert_only_for_the_app(api: Api, app_engine: Engine) -> None:
    api.product("MILK-400G")
    for sql in (
        "UPDATE catalog.product SET name = 'x'",
        "DELETE FROM catalog.product",
        "UPDATE core.tenant SET name = 'x'",
        "DELETE FROM core.tenant",
    ):
        with app_engine.connect() as conn:
            set_tenant(conn, api.tenant_id)
            with pytest.raises(ProgrammingError) as info:
                conn.execute(text(sql))
        assert isinstance(info.value.orig, pg_errors.InsufficientPrivilege), sql
