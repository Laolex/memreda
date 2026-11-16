"""Core kernel: clock, strict decimals, actor identity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext
from uuid import uuid4

import pytest

from memreda.core.clock import FixedClock, SystemClock, ensure_utc
from memreda.core.decimal import DECIMAL_CONTEXT, decimal_places, parse_strict_decimal
from memreda.core.identity import Actor, ActorKind, Role


def test_fixed_clock_is_deterministic_and_only_moves_forward() -> None:
    clock = FixedClock(datetime(2026, 1, 1, 13, 0, tzinfo=timezone(timedelta(hours=1))))
    assert clock.now() == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert clock.now().tzinfo is UTC
    clock.advance(timedelta(minutes=5))
    assert clock.now() == datetime(2026, 1, 1, 12, 5, tzinfo=UTC)
    with pytest.raises(ValueError, match="backwards"):
        clock.advance(timedelta(seconds=-1))


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        ensure_utc(datetime(2026, 1, 1))  # noqa: DTZ001 - deliberately naive
    with pytest.raises(ValueError, match="naive"):
        FixedClock(datetime(2026, 1, 1))  # noqa: DTZ001


def test_system_clock_is_aware_utc() -> None:
    assert SystemClock().now().tzinfo is UTC


@pytest.mark.parametrize("text", ["0", "12", "-3", "+4", "1.50", "0.000001"])
def test_plain_decimals_parse_exactly(text: str) -> None:
    assert parse_strict_decimal(text) == Decimal(text)


@pytest.mark.parametrize(
    "text", ["", " 1", "1 ", "1e3", "1E3", "NaN", "Infinity", "1,000", "1.", ".5", "١٢"]
)
def test_non_plain_decimals_are_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="plain decimal"):
        parse_strict_decimal(text)


def test_decimal_places_counts_written_digits() -> None:
    assert decimal_places(Decimal("1.50")) == 2
    assert decimal_places(Decimal("12")) == 0


def test_decimal_context_raises_instead_of_rounding() -> None:
    with localcontext(DECIMAL_CONTEXT), pytest.raises(Inexact):
        Decimal(1) / Decimal(3)


def test_service_actor_cannot_hold_approver() -> None:
    with pytest.raises(ValueError, match="approver"):
        Actor("svc", uuid4(), ActorKind.SERVICE, frozenset({Role.APPROVER}), "test")


@pytest.mark.parametrize("subject", ["", "   "])
def test_actor_requires_explicit_subject(subject: str) -> None:
    with pytest.raises(ValueError, match="subject"):
        Actor(subject, uuid4(), ActorKind.HUMAN, frozenset(), "test")
