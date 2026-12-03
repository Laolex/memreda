"""Input hash ``fcast-input-v1`` (design 7.2, I-F14).

SHA-256 over canonical JSON lines, one per date of the window in calendar order. Masked days
are present, as masked, so replacing a missing day by an observed zero changes the hash
(I-F7). The quantity of a masked day is never hashed: it is not used by any model.
Changing this encoding invalidates stored hashes and needs a new format version
(``fcast-input-v2``), as for ingestion's ``result_sha256``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from memreda.core.canonical import (
    CANON_VERSION,
    canonical_json,
    sha256_canonical_lines,
    sha256_hex,
    sha256_lines,
)
from memreda.core.decimal import decimal_str
from memreda.forecasting.domain.config import QUANTILE_GRID_ID, ForecastConfig, ModelConfig
from memreda.forecasting.domain.models.base import ForecastResult
from memreda.forecasting.domain.policy import Policy
from memreda.forecasting.domain.quantiles import fraction_to_decimal6
from memreda.forecasting.domain.records import RunRecord
from memreda.forecasting.domain.series import DayState, TrainingSeries

INPUT_FORMAT = "fcast-input-v1"

_STATE_CODE = {
    DayState.USABLE_POSITIVE: "usable",
    DayState.USABLE_ZERO: "usable",
    DayState.MASKED_MISSING: "missing",
    DayState.MASKED_CENSORED: "censored",
    DayState.MASKED_PRE_EXPOSURE: "pre_exposure",
}


def input_sha256(
    series: TrainingSeries, *, store_id: UUID, product_id: UUID, horizon_days: int
) -> str:
    exposure = series.exposure
    header: list[object] = [
        "hdr",
        INPUT_FORMAT,
        str(store_id),
        str(product_id),
        series.base_unit,
        series.origin.isoformat(),
        horizon_days,
        None if exposure.start is None else _iso(exposure.start),
        exposure.basis.value,
        exposure.policy.value,
    ]
    lines: list[object] = [header]
    for day in series.days:
        quantity = None if day.value is None else decimal_str(day.value)
        lines.append(
            ["d", day.date.isoformat(), _STATE_CODE[day.state], quantity, day.censoring.value]
        )
    return sha256_lines(lines)


def _iso(value: date) -> str:
    return value.isoformat()


# ---------------------------------------------------------------- output, config, content
OUTPUT_FORMAT = "fcast-output-v1"
OUTPUT_FORMAT_WINDOWS = "fcast-output-v2"  # v1 plus one "w" line per window
CONTENT_FORMAT = "fcast-content-v1"


def output_sha256(result: ForecastResult, *, model_id: str, model_version: str) -> str:
    """SHA-256 of one model's forecast: quantiles and mean as exact text, plus each day's spec.

    Baselines have no windows (design 5.4) and keep ``fcast-output-v1`` exactly. A result with
    windows is ``fcast-output-v2``: the same lines plus one per window. Changing either
    encoding invalidates stored hashes.
    """
    fmt = OUTPUT_FORMAT if result.windows is None else OUTPUT_FORMAT_WINDOWS
    lines: list[object] = [["hdr", fmt, model_id, model_version, QUANTILE_GRID_ID]]
    for day in result.days:
        mean = decimal_str(fraction_to_decimal6(day.distribution.mean_exact()))
        lines.append(
            [
                "p",
                day.target_date.isoformat(),
                day.horizon_step,
                [decimal_str(q) for q in day.quantiles()],
                mean,
                day.spec(),
            ]
        )
    for window in result.windows or ():
        lines.append(["w", window.spec()])
    return sha256_lines(lines)


def config_sha256(
    *,
    forecast_config: ForecastConfig,
    model_config: ModelConfig,
    policy: Policy,
    horizon_days: int,
) -> str:
    """Hash of every default and rule that shapes a forecast. Changing any changes the hash."""
    return sha256_hex(
        canonical_json(
            config_document(
                forecast_config=forecast_config,
                model_config=model_config,
                policy=policy,
                horizon_days=horizon_days,
            )
        )
    )


def config_document(
    *,
    forecast_config: ForecastConfig,
    model_config: ModelConfig,
    policy: Policy,
    horizon_days: int,
) -> dict[str, Any]:
    """The document ``config_sha256`` hashes; a stored run keeps it as ``config``."""
    return {
        "forecast": forecast_config.canonical(),
        "model": model_config.canonical(),
        "policy": policy.canonical(),
        "horizon_days": horizon_days,
        "quantile_grid": QUANTILE_GRID_ID,
    }


def content_sha256(
    *,
    store_id: UUID,
    origin: date,
    horizon_days: int,
    as_of_utc_iso: str,
    seed: int,
    config_hash: str,
    series: Sequence[tuple[UUID, str, str | None, str | None, str | None, str | None]],
) -> str:
    """Identity of a forecast request's *content*.

    ``series`` is ``(product_id, outcome, reason_code, input_hash, primary_output_hash,
    baseline_output_hash)`` in the requested order. Nothing time-varying (no generation
    instant) and no evaluation result is included, so a preview and a later persisted run of
    the same request carry the same value (I-F22).
    """
    lines: list[object] = [
        [
            "hdr",
            CONTENT_FORMAT,
            str(store_id),
            origin.isoformat(),
            horizon_days,
            as_of_utc_iso,
            seed,
            config_hash,
        ]
    ]
    for product_id, outcome, reason, input_hash, primary, baseline in series:
        lines.append(["s", str(product_id), outcome, reason, input_hash, primary, baseline])
    return sha256_lines(lines)


# ---------------------------------------------------------------- request and run (task 19)
REQUEST_FORMAT = "fcast-request-v1"
RUN_FORMAT = "fcast-run-v1"


def request_sha256(
    *,
    tenant_id: UUID,
    store_id: UUID,
    product_ids: Sequence[UUID],
    origin_date: date,
    horizon_days: int,
    as_of: datetime | None,
    seed: int,
    policy_id: str,
) -> str:
    """Identity of what a client asked for (design 7.2a), canon-v1 lines.

    Every field of the request body that changes the computation, plus the tenant, exactly as
    sent: ``as_of`` is the requested knowledge time or ``null`` (not the resolved time), and
    products keep their requested order (it is the order of the stored series). Server-side
    configuration is not here: it is recorded in the run (``config``, ``config_sha256``), and
    a retry after a configuration change is still the same request.
    """
    return sha256_canonical_lines(
        [
            ["hdr", REQUEST_FORMAT, CANON_VERSION],
            ["tenant", tenant_id],
            ["store", store_id],
            ["products", list(product_ids)],
            ["origin", origin_date],
            ["horizon", horizon_days],
            ["as_of", as_of],
            ["seed", seed],
            ["policy", policy_id],
        ]
    )


RUN_EXCLUDED = frozenset({"id", "generated_at", "run_sha256"})
SERIES_EXCLUDED = frozenset({"id", "points", "windows"})


def run_sha256(run: RunRecord) -> str:
    """Integrity of a stored run (design 7.2a), canon-v1 lines.

    Covers every stored field of the run, every series in request order (its position), every
    point and every window, including policy definition, config, chains with their reasons,
    model parameters, distribution specs, flags, exposure, provenance and the request and
    content hashes. Excluded, and why: ``run_sha256`` itself; the run id and forecast ids,
    which are surrogate keys drawn at write time (series are referenced by position instead);
    ``generated_at``, the wall-clock instant of computation, which is stored but is not part of
    what was computed.
    """
    fields = {f: getattr(run, f) for f in run.__dataclass_fields__ if f not in RUN_EXCLUDED}
    fields.pop("series")
    lines: list[object] = [["hdr", RUN_FORMAT, CANON_VERSION], ["run", fields]]
    for position, s in enumerate(run.series):
        body = {f: getattr(s, f) for f in s.__dataclass_fields__ if f not in SERIES_EXCLUDED}
        body["fallback_chain"] = [entry.as_dict() for entry in s.fallback_chain]
        lines.append(["s", position, body])
        lines += [["p", position, _fields(p)] for p in s.points]
        lines += [["w", position, _fields(w)] for w in s.windows]
    return sha256_canonical_lines(lines)


def _fields(obj: Any) -> dict[str, Any]:
    return {f: getattr(obj, f) for f in obj.__dataclass_fields__}
