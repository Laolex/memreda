"""Catalog rules: alias normalization, codes, units, supplier terms."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from memreda.catalog.api import (
    AliasKind,
    BaseUnit,
    CatalogRuleViolation,
    CatalogSnapshot,
    ConversionError,
    SnapshotProduct,
    TermsWindow,
    from_base_qty,
    normalize_text,
    parse_factor,
    to_base_qty,
    validate_code,
    validate_supplier_terms,
    validate_timezone,
)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Coke 50cl", "  COKE   50CL "),
        ("ＣＯＫＥ　５０ｃｌ", "coke 50cl"),  # full-width forms (NFKC)
        ("Peak\tMilk\n400g", "peak milk 400g"),
        ("STRASSE", "straße"),  # case folding, not just lower()
    ],
)
def test_aliases_that_differ_only_in_form_collide(a: str, b: str) -> None:
    assert normalize_text(a) == normalize_text(b)


@pytest.mark.parametrize(("a", "b"), [("Coke 50cl", "Coke-50cl"), ("Milo 400g", "Milo 40Og")])
def test_punctuation_and_characters_are_significant(a: str, b: str) -> None:
    assert normalize_text(a) != normalize_text(b)


def _snapshot(alias_to: object, sku_owner: object) -> CatalogSnapshot:
    a, b = uuid4(), uuid4()
    products = {
        a: SnapshotProduct(a, "SKU-A", BaseUnit.EACH),
        b: SnapshotProduct(b, "SKU-B", BaseUnit.EACH),
    }
    owner = {"a": a, "b": b}
    aliases = {("pos", AliasKind.CODE, "sku-b"): owner[str(alias_to)]} if alias_to else {}
    sku = {"SKU-B": owner[str(sku_owner)]} if sku_owner else {}
    return CatalogSnapshot(products, sku, aliases)


def test_alias_and_sku_agreeing_resolve() -> None:
    snap = _snapshot("b", "b")
    assert snap.resolve("POS", AliasKind.CODE, " SKU-B").product_id is not None


def test_alias_and_sku_disagreeing_are_ambiguous() -> None:
    result = _snapshot("a", "b").resolve("pos", AliasKind.CODE, "SKU-B")
    assert result.ambiguous is True
    assert result.product_id is None


def test_name_matching_never_falls_back_to_sku() -> None:
    assert _snapshot(None, "b").resolve("pos", AliasKind.NAME, "SKU-B").product_id is None


def test_unknown_values_stay_unknown() -> None:
    result = _snapshot(None, None).resolve("pos", AliasKind.CODE, "SKU-B")
    assert (result.product_id, result.ambiguous) == (None, False)


@pytest.mark.parametrize("code", ["A", "LAGOS-01", "x.y_z/1"])
def test_valid_codes(code: str) -> None:
    assert validate_code(code, field="sku") == code


@pytest.mark.parametrize("code", ["", " A", "A B", "-A", "a" * 65, "=SUM(A1)"])
def test_invalid_codes(code: str) -> None:
    with pytest.raises(CatalogRuleViolation, match="sku"):
        validate_code(code, field="sku")


def test_timezones_must_be_iana() -> None:
    assert validate_timezone("Africa/Lagos") == "Africa/Lagos"
    for bad in ("WAT", "UTC+1", "Lagos", "../etc/passwd"):
        with pytest.raises(CatalogRuleViolation):
            validate_timezone(bad)


@pytest.mark.parametrize("text", ["24", "0.5", "1.000001", "12.5"])
def test_valid_factors(text: str) -> None:
    assert parse_factor(text) == Decimal(text)


@pytest.mark.parametrize("text", ["0", "-2", "1e3", "1.0000001", "abc", "", "NaN", "1000000000000"])
def test_invalid_factors(text: str) -> None:
    with pytest.raises(CatalogRuleViolation, match="factor"):
        parse_factor(text)


@pytest.mark.invariant("I-D8")
def test_conversion_is_exact_and_invertible() -> None:
    conversions = {"carton": Decimal(24), "half": Decimal("0.5")}
    base = to_base_qty(Decimal(3), "Carton ", base_unit=BaseUnit.EACH, conversions=conversions)
    assert base == Decimal(72)
    assert isinstance(base, Decimal)
    assert from_base_qty(base, Decimal(24)) == Decimal(3)


@pytest.mark.parametrize("unit", [None, "", "each", " EACH "])
def test_base_unit_or_no_unit_has_factor_one(unit: str | None) -> None:
    assert to_base_qty(Decimal(5), unit, base_unit=BaseUnit.EACH, conversions={}) == 5


def test_rounding_rule_is_reject_never_round() -> None:
    kg = {"g": Decimal("0.001")}
    assert to_base_qty(Decimal("1.5"), "g", base_unit=BaseUnit.KG, conversions=kg) == Decimal(
        "0.0015"
    )
    assert (
        to_base_qty(Decimal("0.0005"), "g", base_unit=BaseUnit.KG, conversions=kg)
        is ConversionError.EXCESS_PRECISION
    )
    assert (
        to_base_qty(Decimal("1.5"), None, base_unit=BaseUnit.EACH, conversions={})
        is ConversionError.NON_INTEGER_DISCRETE
    )
    assert (
        to_base_qty(Decimal("2"), "crate", base_unit=BaseUnit.EACH, conversions={})
        is ConversionError.UNKNOWN_UNIT
    )
    assert (
        to_base_qty(
            Decimal(10) ** 17,
            "carton",
            base_unit=BaseUnit.EACH,
            conversions={"carton": Decimal(24)},
        )
        is ConversionError.OUT_OF_RANGE
    )


def _terms(**kw: object) -> None:
    args: dict[str, object] = {
        "pack_size_base_qty": Decimal(24),
        "base_unit": BaseUnit.EACH,
        "moq_packs": 1,
        "unit_cost_minor": 120_000,
        "currency": "NGN",
        "lead_time_days_min": 2,
        "lead_time_days_max": 5,
        "window": TermsWindow(date(2026, 1, 1), None),
    }
    args.update(kw)
    validate_supplier_terms(**args)  # type: ignore[arg-type]


def test_valid_supplier_terms() -> None:
    _terms()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"pack_size_base_qty": Decimal("1.5")}, "invalid_pack_size"),
        ({"pack_size_base_qty": Decimal(0)}, "invalid_pack_size"),
        ({"moq_packs": 0}, "invalid_moq"),
        ({"unit_cost_minor": -1}, "invalid_unit_cost"),
        ({"currency": "USD"}, "unsupported_currency"),
        ({"lead_time_days_min": 6}, "invalid_lead_time"),
        ({"window": TermsWindow(date(2026, 2, 1), date(2026, 1, 1))}, "invalid_validity"),
    ],
)
def test_invalid_supplier_terms(change: dict[str, object], code: str) -> None:
    with pytest.raises(CatalogRuleViolation) as info:
        _terms(**change)
    assert info.value.code == code


def test_fractional_pack_allowed_for_continuous_units() -> None:
    _terms(pack_size_base_qty=Decimal("2.5"), base_unit=BaseUnit.KG)


def test_terms_windows_overlap_inclusively() -> None:
    jan = TermsWindow(date(2026, 1, 1), date(2026, 1, 31))
    assert jan.overlaps(TermsWindow(date(2026, 1, 31), None))
    assert not jan.overlaps(TermsWindow(date(2026, 2, 1), None))
    assert TermsWindow(date(2026, 1, 1), None).overlaps(TermsWindow(date(2030, 1, 1), None))
