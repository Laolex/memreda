"""HTTP adapter for forecast previews (``/api/v1/forecast-previews``). Read-only.

A preview computes a forecast on request and stores nothing (``persisted`` is always false).
Every requested product appears exactly once with an outcome, a reason in plain language when it
is not forecast, its data summary, its flags and its provenance. Values are labelled
``estimated``. Decimals are JSON strings. There is no confidence score.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from memreda.application.forecasting import (
    ForecastingService,
    PreviewRequest,
    PreviewView,
    RunOutcome,
    RunRequest,
    SeriesPreview,
)
from memreda.core.auth import CurrentActor
from memreda.core.decimal import decimal_str
from memreda.forecasting.api import (
    FLAGS,
    LEVEL_LABELS,
    LEVELS,
    QUANTILE_GRID_ID,
    REASON_TEXT,
    SLICE_V0,
    DayForecast,
    ReasonCode,
    RoleResult,
    WindowDistribution,
    fraction_to_decimal6,
)

router = APIRouter(prefix="/api/v1", tags=["forecasting"])


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompareIn(_In):
    origins: int = 4
    spacing_days: int = 7


class PreviewIn(_In):
    store_id: UUID
    product_ids: list[UUID]
    origin_date: date
    horizon_days: int = 14
    as_of: datetime | None = None
    seed: int = 0
    policy: Literal["slice_v0"] = "slice_v0"
    compare: CompareIn = CompareIn()
    history_days: int = 120


class FlagOut(BaseModel):
    code: str
    severity: str
    text: str


class ChainEntryOut(BaseModel):
    model_id: str
    version: str
    status: str
    reasons: list[str]


class HistoryDayOut(BaseModel):
    date: date
    # usable_positive, usable_zero, masked_missing, masked_censored or masked_pre_exposure
    state: str
    quantity_base_qty: str | None  # null for every masked state, never "0"
    censoring: str
    from_coverage: bool


class DayForecastOut(BaseModel):
    target_date: date
    horizon_step: int
    median_base_qty: str
    mean_base_qty: str
    quantiles: dict[str, str]
    derivation: dict[str, Any]


class WindowOut(BaseModel):
    """Cumulative demand over ``[origin + 1, origin + days]`` (design 5.4)."""

    days: int
    mean_base_qty: str  # the sum of the daily means
    quantiles: dict[str, str]
    method: str  # "mc_cumulative_samples"
    mc_paths: int
    dependence: str
    unsupported_levels: list[str]


class RoleOut(BaseModel):
    role: str
    outcome: str
    requested_model: str | None
    model_id: str | None
    model_version: str | None
    reason_code: str | None
    reason_text: str | None
    reason_detail: dict[str, Any]
    contributing_conditions: list[str]
    fallback_chain: list[ChainEntryOut]
    flags: list[FlagOut]
    degraded: bool
    params: dict[str, Any]
    forecast: list[DayForecastOut]
    windows: list[WindowOut]
    windows_unavailable_reason: str | None
    output_sha256: str | None


class PreviewProductOut(BaseModel):
    id: UUID
    sku: str
    name: str
    base_unit: str
    is_discrete: bool


class ExposureOut(BaseModel):
    start: date | None
    basis: str
    policy: str
    leading_days_masked: int


class ProvenanceOut(BaseModel):
    input_sha256: str | None
    input_format: str
    input_batch_ids: list[UUID]
    series_seed: int
    exposure: ExposureOut | None


class SeriesOut(BaseModel):
    product: PreviewProductOut
    outcome: str
    reason_code: str | None
    reason_text: str | None
    data_summary: dict[str, Any] | None
    history: list[HistoryDayOut]
    primary: RoleOut
    baseline: RoleOut | None
    provenance: ProvenanceOut


class PreviewStoreOut(BaseModel):
    id: UUID
    code: str
    name: str
    timezone: str


class PolicyOut(BaseModel):
    policy_id: str
    version: str
    primary_candidates: list[str]
    baseline_candidates: list[str]
    comparators: list[str]


class RunMetadataOut(BaseModel):
    code_version: str
    lock_sha256: str
    platform: dict[str, str]
    flags: list[str]


class CountsOut(BaseModel):
    requested: int
    produced: int
    not_produced: int


class QuantileGridOut(BaseModel):
    id: str
    levels: list[str]


class CompareOut(BaseModel):
    origins: int
    spacing_days: int


class PreviewOut(BaseModel):
    persisted: Literal[False] = False
    value_kind: Literal["estimated"] = "estimated"
    status: str
    data_origin: str  # "live" | "demonstration"
    store: PreviewStoreOut
    origin_date: date
    horizon_days: int
    as_of: datetime
    seed: int
    policy: PolicyOut
    quantile_grid: QuantileGridOut
    config_sha256: str
    content_sha256: str
    run_metadata: RunMetadataOut
    counts: CountsOut
    series: list[SeriesOut]
    compare: CompareOut
    comparison: dict[str, Any] | None
    comparison_sha256: str | None


def _flags(codes: frozenset[str]) -> list[FlagOut]:
    return [
        FlagOut(code=c, severity=FLAGS[c].severity.value, text=FLAGS[c].text) for c in sorted(codes)
    ]


def _day(day: DayForecast) -> DayForecastOut:
    quantiles = day.quantiles()
    return DayForecastOut(
        target_date=day.target_date,
        horizon_step=day.horizon_step,
        median_base_qty=decimal_str(day.median),
        mean_base_qty=decimal_str(fraction_to_decimal6(day.distribution.mean_exact())),
        quantiles={label: decimal_str(q) for label, q in zip(LEVEL_LABELS, quantiles, strict=True)},
        derivation=dict(day.derivation),
    )


def _window(window: WindowDistribution) -> WindowOut:
    return WindowOut(
        days=window.days,
        mean_base_qty=decimal_str(window.mean_decimal),
        quantiles={
            label: decimal_str(q) for label, q in zip(LEVEL_LABELS, window.quantiles, strict=True)
        },
        method=window.method,
        mc_paths=window.mc_paths,
        dependence=window.dependence,
        unsupported_levels=[str(fraction_to_decimal6(u)) for u in window.unsupported_levels],
    )


def _role(result: RoleResult, output_hash: str | None) -> RoleOut:
    reason = result.reason_code
    return RoleOut(
        role=result.role.value,
        outcome=result.outcome.value,
        requested_model=result.requested_model,
        model_id=result.model_id,
        model_version=result.model_version,
        reason_code=None if reason is None else reason.value,
        reason_text=None if reason is None else REASON_TEXT[ReasonCode(reason)],
        reason_detail=dict(result.reason_detail),
        contributing_conditions=list(result.contributing),
        fallback_chain=[ChainEntryOut(**c.as_dict()) for c in result.chain],
        flags=_flags(result.flags),
        degraded=result.degraded,
        params={} if result.result is None else dict(result.result.params),
        forecast=[] if result.result is None else [_day(d) for d in result.result.days],
        windows=[] if result.result is None else [_window(w) for w in result.result.windows or ()],
        windows_unavailable_reason=None
        if result.result is None or result.result.windows is not None
        else "no_joint_distribution",
        output_sha256=output_hash,
    )


def _quantity(value: Decimal | None) -> str | None:
    return None if value is None else decimal_str(value)


def _series(s: SeriesPreview) -> SeriesOut:
    primary = s.forecast.primary
    reason = primary.reason_code
    exposure = None
    if s.series is not None:
        info = s.series.exposure
        exposure = ExposureOut(
            start=info.start,
            basis=info.basis.value,
            policy=info.policy.value,
            leading_days_masked=info.days_masked,
        )
    return SeriesOut(
        product=PreviewProductOut(
            id=s.product.id,
            sku=s.product.sku,
            name=s.product.name,
            base_unit=s.product.base_unit.value,
            is_discrete=s.product.base_unit.is_discrete,
        ),
        outcome=primary.outcome.value,
        reason_code=None if reason is None else reason.value,
        reason_text=None if reason is None else REASON_TEXT[ReasonCode(reason)],
        data_summary=None if s.profile is None else s.profile.summary(),
        history=[
            HistoryDayOut(
                date=h.date,
                state=h.state,
                quantity_base_qty=_quantity(h.quantity),
                censoring=h.censoring,
                from_coverage=h.from_coverage,
            )
            for h in s.history
        ],
        primary=_role(primary, s.primary_output_sha256),
        baseline=None
        if s.forecast.baseline is None
        else _role(s.forecast.baseline, s.baseline_output_sha256),
        provenance=ProvenanceOut(
            input_sha256=s.input_sha256,
            input_format="fcast-input-v1",
            input_batch_ids=list(s.input_batch_ids),
            series_seed=s.series_seed,
            exposure=exposure,
        ),
    )


class ForecastRunIn(_In):
    """A request to compute and store a forecast run (task 19). ``client_request_id`` is the
    idempotency key: one logical operation per tenant, bound to this body."""

    client_request_id: UUID
    store_id: UUID
    product_ids: list[UUID]
    origin_date: date
    horizon_days: int = 14
    as_of: datetime | None = None
    seed: int = 0
    policy_id: str = SLICE_V0.policy_id


class ForecastRunSeriesOut(BaseModel):
    product_id: UUID
    role: str
    outcome: str
    reason_code: str | None
    model_id: str | None
    model_version: str | None
    output_sha256: str | None
    points: int


class ForecastRunOut(BaseModel):
    run_id: UUID
    created: bool
    status: str
    origin_date: date
    horizon_days: int
    as_of: datetime | None
    generated_at: datetime
    requested_by: str
    policy_id: str
    policy_version: str
    config_sha256: str
    request_sha256: str
    content_sha256: str
    run_sha256: str
    series_requested: int
    series_produced: int
    data_origin: str
    series: list[ForecastRunSeriesOut]


def _run_out(outcome: RunOutcome) -> ForecastRunOut:
    run = outcome.run
    return ForecastRunOut(
        run_id=run.id,
        created=outcome.created,
        status=run.status,
        origin_date=run.origin_date,
        horizon_days=run.horizon_days,
        as_of=run.as_of,
        generated_at=run.generated_at,
        requested_by=run.requested_by,
        policy_id=run.policy_id,
        policy_version=run.policy_version,
        config_sha256=run.config_sha256,
        request_sha256=run.request_sha256,
        content_sha256=run.content_sha256,
        run_sha256=run.run_sha256,
        series_requested=run.series_requested,
        series_produced=run.series_produced,
        data_origin=run.data_origin,
        series=[
            ForecastRunSeriesOut(
                product_id=s.product_id,
                role=s.role,
                outcome=s.outcome,
                reason_code=s.reason_code,
                model_id=s.model_id,
                model_version=s.model_version,
                output_sha256=s.output_sha256,
                points=len(s.points),
            )
            for s in run.series
        ],
    )


def _preview(view: PreviewView) -> PreviewOut:
    produced = sum(1 for s in view.series if s.produced)
    return PreviewOut(
        status=view.status,
        data_origin=view.tenant.data_origin.value,
        store=PreviewStoreOut(
            id=view.store.id,
            code=view.store.code,
            name=view.store.name,
            timezone=view.store.timezone,
        ),
        origin_date=view.origin_date,
        horizon_days=view.horizon_days,
        as_of=view.as_of,
        seed=view.seed,
        policy=PolicyOut(**view.policy.canonical()),
        quantile_grid=QuantileGridOut(
            id=QUANTILE_GRID_ID, levels=[str(fraction_to_decimal6(p)) for p in LEVELS]
        ),
        config_sha256=view.config_sha256,
        content_sha256=view.content_sha256,
        run_metadata=RunMetadataOut(**view.run_metadata.as_dict()),  # type: ignore[arg-type]
        counts=CountsOut(
            requested=len(view.series), produced=produced, not_produced=len(view.series) - produced
        ),
        series=[_series(s) for s in view.series],
        compare=CompareOut(origins=view.compare_origins, spacing_days=view.compare_spacing_days),
        comparison=None if view.comparison is None else view.comparison.as_dict(),
        comparison_sha256=view.comparison_sha256,
    )


def _service(request: Request) -> ForecastingService:
    service: ForecastingService = request.app.state.forecasting
    return service


@router.post("/forecast-previews", response_model=PreviewOut)
def create_forecast_preview(body: PreviewIn, actor: CurrentActor, request: Request) -> PreviewOut:
    """Compute a forecast for 1 to 20 products of one store. Nothing is stored.

    Repeating the request with the same ``as_of`` returns the same ``content_sha256``.
    """
    view = _service(request).preview(
        actor,
        PreviewRequest(
            store_id=body.store_id,
            product_ids=tuple(body.product_ids),
            origin_date=body.origin_date,
            horizon_days=body.horizon_days,
            as_of=body.as_of,
            seed=body.seed,
            compare_origins=body.compare.origins,
            compare_spacing_days=body.compare.spacing_days,
            history_days=body.history_days,
        ),
    )
    return _preview(view)


@router.post("/forecast-runs", response_model=ForecastRunOut)
def create_forecast_run(
    body: ForecastRunIn, actor: CurrentActor, request: Request
) -> ForecastRunOut:
    """Compute a forecast and store the run (task 19).

    Idempotent per tenant and ``client_request_id``: resubmitting the same
    request key returns the stored run without recomputing (``created`` is false).
    A different body with the same key is a 409.
    """
    outcome = _service(request).create_run(
        actor,
        RunRequest(
            client_request_id=body.client_request_id,
            store_id=body.store_id,
            product_ids=tuple(body.product_ids),
            origin_date=body.origin_date,
            horizon_days=body.horizon_days,
            as_of=body.as_of,
            seed=body.seed,
            policy_id=body.policy_id,
        ),
    )
    return _run_out(outcome)
