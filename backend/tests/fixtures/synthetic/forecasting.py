"""SYNTHETIC forecasting test data. Every value here is invented by code; none is real.

Day tokens describe one calendar date compactly:

* ``7`` / ``"7"``  observed sales of 7 (``0`` is an explicit zero row)
* ``"z"``          a zero created by a coverage claim (status ``observed_zero``)
* ``"m"``          missing: no row and no claim
* ``("c", q)``     sales of ``q`` on a day whose stock count was zero (possibly censored)
* ``("cm",)``      censored with no sales row
* ``("p", q)``     sales of ``q`` with a positive stock count that day
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from memreda.core.random import CounterRandom
from memreda.forecasting.domain.config import ForecastConfig, ModelConfig
from memreda.forecasting.domain.gates import GateResult, evaluate_gates, unsupported_input_result
from memreda.forecasting.domain.models.base import ForecastModel
from memreda.forecasting.domain.models.registry import default_registry
from memreda.forecasting.domain.policy import (
    SLICE_V0,
    Policy,
    SeriesForecast,
    generate_for_series,
    reject_series,
)
from memreda.forecasting.domain.series import (
    Censoring,
    DayInput,
    ExposureBasis,
    ExposureEvidence,
    InputStatus,
    RejectedInput,
    SeriesView,
    TrainingSeries,
    build_series,
    profile_series,
)

SYNTHETIC = True
ORIGIN = date(2026, 3, 1)
STORE = UUID(int=0xA1)
PRODUCT = UUID(int=0xB2)
COVERAGE_BATCH = UUID(int=0xC3)
SALES_BATCH = UUID(int=0xD4)

Token = Any


def day_input(day: date, token: Token) -> DayInput:
    if token == "m":
        return DayInput(day, InputStatus.MISSING, None, Censoring.NO_INVENTORY_EVIDENCE)
    if token == "z":
        return DayInput(
            day,
            InputStatus.OBSERVED_ZERO,
            Decimal(0),
            Censoring.NO_INVENTORY_EVIDENCE,
            coverage_batch_id=COVERAGE_BATCH,
        )
    if isinstance(token, tuple):
        kind = token[0]
        if kind == "c":
            return DayInput(
                day,
                InputStatus.OBSERVED,
                Decimal(str(token[1])),
                Censoring.POSSIBLY_CENSORED,
                snapshots=1,
                zero_on_hand_snapshots=1,
                batch_ids=(SALES_BATCH,),
            )
        if kind == "cm":
            return DayInput(
                day,
                InputStatus.MISSING,
                None,
                Censoring.POSSIBLY_CENSORED,
                snapshots=1,
                zero_on_hand_snapshots=1,
            )
        if kind == "p":
            return DayInput(
                day,
                InputStatus.OBSERVED,
                Decimal(str(token[1])),
                Censoring.NO_STOCKOUT_OBSERVED,
                snapshots=1,
                batch_ids=(SALES_BATCH,),
            )
        raise ValueError(f"unknown token {token!r}")
    return DayInput(
        day,
        InputStatus.OBSERVED,
        Decimal(str(token)),
        Censoring.NO_INVENTORY_EVIDENCE,
        batch_ids=(SALES_BATCH,),
    )


def days_from_tokens(tokens: Sequence[Token], origin: date = ORIGIN) -> list[DayInput]:
    """The last token is the origin; earlier tokens are the preceding consecutive days."""
    n = len(tokens)
    return [day_input(origin - timedelta(days=n - 1 - i), t) for i, t in enumerate(tokens)]


def evidence_before_window(origin: date = ORIGIN, window: int = 400) -> ExposureEvidence:
    """Exposure known from before the window: nothing may be masked (all-history basis)."""
    return ExposureEvidence(origin - timedelta(days=window), ExposureBasis.ALL_HISTORY)


NO_EVIDENCE = ExposureEvidence(None, ExposureBasis.ALL_HISTORY)


def build(
    tokens: Sequence[Token],
    *,
    origin: date = ORIGIN,
    exposure: ExposureEvidence | None = None,
    config: ForecastConfig | None = None,
    is_discrete: bool = True,
    base_unit: str = "each",
) -> TrainingSeries:
    series = build_series(
        days_from_tokens(tokens, origin),
        origin=origin,
        base_unit=base_unit,
        is_discrete=is_discrete,
        exposure=exposure if exposure is not None else evidence_before_window(origin),
        config=config or ForecastConfig(),
    )
    assert isinstance(series, TrainingSeries), series
    return series


# ---------------------------------------------------------------- negative control
def compressed_lag_pairs(view: SeriesView, lag: int) -> list[tuple[date, Decimal, Decimal]]:
    """FAULT (kept for the fault-injection suite): drop masked dates and renumber positions.

    The result pairs values ``lag`` *positions* apart among usable values, so a gap moves
    every later lag, weekday and seasonal phase. A correct implementation never does this.
    """
    usable = list(view.usable())
    return [(usable[i][0], usable[i][1], usable[i + lag][1]) for i in range(len(usable) - lag)]


def brute_force_lag_pairs(
    tokens_usable: dict[date, Decimal], lag: int
) -> list[tuple[date, Decimal, Decimal]]:
    """Independent definition of ``lag_pairs`` from a date-to-value mapping."""
    delta = timedelta(days=lag)
    return [
        (d, v, tokens_usable[d + delta])
        for d, v in sorted(tokens_usable.items())
        if d + delta in tokens_usable
    ]


# ---------------------------------------------------------------- end-to-end single series
WEEKLY = (10, 12, 8, 9, 15, 20, 5)  # Monday..Sunday, a synthetic weekly rhythm


def weekly_tokens(n: int, origin: date = ORIGIN, pattern: Sequence[int] = WEEKLY) -> list[Token]:
    """``n`` days ending at ``origin`` whose value depends only on the weekday."""
    return [pattern[(origin - timedelta(days=n - 1 - i)).weekday()] for i in range(n)]


def noisy_weekly_tokens(
    n: int,
    *,
    seed: int = 1,
    origin: date = ORIGIN,
    amplitude: int = 3,
    pattern: Sequence[int] = WEEKLY,
) -> list[Token]:
    """SYNTHETIC weekly rhythm plus seeded integer noise in ``[-amplitude, +amplitude]``."""
    rng = CounterRandom(seed)
    out: list[Token] = []
    for i in range(n):
        day = origin - timedelta(days=n - 1 - i)
        noise = int(rng.uniform(i) * (2 * amplitude + 1)) - amplitude
        out.append(max(0, pattern[day.weekday()] + noise))
    return out


def forecast(
    tokens: Sequence[Token],
    *,
    horizon: int = 14,
    origin: date = ORIGIN,
    exposure: ExposureEvidence | None = None,
    is_discrete: bool = True,
    base_unit: str = "each",
    seed: int = 7,
    policy: Policy = SLICE_V0,
    registry: dict[str, ForecastModel] | None = None,
    model_cfg: ModelConfig | None = None,
) -> SeriesForecast:
    """Gates, then the policy, exactly as the application layer will call them."""
    cfg = ForecastConfig()
    built = build_series(
        days_from_tokens(tokens, origin),
        origin=origin,
        base_unit=base_unit,
        is_discrete=is_discrete,
        exposure=exposure if exposure is not None else evidence_before_window(origin),
        config=cfg,
    )
    if isinstance(built, RejectedInput):
        versions = {
            m: (registry or default_registry())[m].version for m in policy.primary_candidates
        }
        return reject_series(policy, unsupported_input_result(built), versions=versions)
    profile = profile_series(built, cfg)
    gate: GateResult = evaluate_gates(profile, cfg)
    return generate_for_series(
        policy,
        built,
        profile,
        gate,
        horizon=horizon,
        model_cfg=model_cfg or ModelConfig(),
        rng=CounterRandom(seed),
        registry=registry or default_registry(),
    )
