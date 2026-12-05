"""HTTP adapter for forecast previews and stored forecast runs (design 9).

A preview computes a forecast on request and stores nothing (``persisted`` is always false).
Every requested product appears exactly once with an outcome, a reason in plain language when it
is not forecast, its data summary, its flags and its provenance. Values are labelled
``estimated``. Decimals are JSON strings. There is no confidence score.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from memreda.application.forecasting import (
    ForecastingService,
    LatestForecast,
    PreviewRequest,
    PreviewView,
    RunOutcome,
    RunRequest,
    SeriesPreview,
    StoredSeries,
    VerifyOutcome,
)
from memreda.core.auth import CurrentActor
from memreda.core.decimal import decimal_str
from memreda.forecasting.api import (
    FLAGS,
    LEVEL_LABELS,
    LEVELS,
    MEDIAN_INDEX,
    QUANTILE_GRID_ID,
    REASON_TEXT,
    RELATIVE_TOLERANCE,
    DayForecast,
    PointRecord,
    ReasonCode,
    RoleResult,
    RunHeader,
    RunRecord,
    SeriesRecord,
    WindowDistribution,
    WindowRecord,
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
    policy: str | None = None  # None: the policy the server runs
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


def _role(result: RoleResult, output_hash: str | None, windows_off: str | None) -> RoleOut:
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
        else (windows_off or "no_joint_distribution"),
        output_sha256=output_hash,
    )


def _quantity(value: Decimal | None) -> str | None:
    return None if value is None else decimal_str(value)


def _series(s: SeriesPreview, windows_off: str | None) -> SeriesOut:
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
        primary=_role(primary, s.primary_output_sha256, windows_off),
        baseline=None
        if s.forecast.baseline is None
        else _role(s.forecast.baseline, s.baseline_output_sha256, windows_off),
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
    policy_id: str | None = None  # None: the policy the server runs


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
        series=[_series(s, view.windows_unavailable_reason) for s in view.series],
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
            policy_id=body.policy,
        ),
    )
    return _preview(view)


@router.post(
    "/forecast-runs",
    status_code=201,
    response_model=ForecastRunOut,
    responses={200: {"model": ForecastRunOut, "description": "The run stored earlier"}},
)
def create_forecast_run(
    body: ForecastRunIn, actor: CurrentActor, request: Request, response: Response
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
    if not outcome.created:
        response.status_code = 200  # an earlier submission of the same request
    return _run_out(outcome)


# ---------------------------------------------------------------- stored runs: reads (task 20)


class StoredPointOut(BaseModel):
    """One stored day. The median is never given without the full quantile set (I-F5)."""

    target_date: date
    horizon_step: int
    median_base_qty: str
    mean_base_qty: str
    quantiles: dict[str, str]
    distribution_spec: dict[str, Any]


class StoredWindowOut(BaseModel):
    days: int
    mean_base_qty: str
    quantiles: dict[str, str]
    method: str
    mc_paths: int
    dependence: str
    unsupported_levels: list[str]


class RunHeaderOut(BaseModel):
    run_id: UUID
    store_id: UUID
    origin_date: date
    horizon_days: int
    as_of: datetime
    generated_at: datetime
    requested_by: str
    status: str
    policy_id: str
    policy_version: str
    seed: int
    config_sha256: str
    request_sha256: str
    content_sha256: str
    run_sha256: str
    code_version: str
    lock_sha256: str
    run_flags: list[str]
    series_requested: int
    series_produced: int
    data_origin: str
    value_kind: Literal["estimated"] = "estimated"


class RunPageOut(BaseModel):
    items: list[RunHeaderOut]
    next_cursor: str | None


class StoredSeriesSummaryOut(BaseModel):
    forecast_id: UUID
    product_id: UUID
    role: str
    outcome: str
    reason_code: str | None
    reason_text: str | None
    model_id: str | None
    model_version: str | None
    degraded: bool
    series_class: str | None
    output_sha256: str | None
    points: int


class RunDetailOut(RunHeaderOut):
    config: dict[str, Any]
    platform: dict[str, str]
    series: list[StoredSeriesSummaryOut]


class StoredSeriesOut(StoredSeriesSummaryOut):
    run: RunHeaderOut
    requested_model: str
    reason_detail: dict[str, Any]
    contributing_conditions: list[str]
    fallback_chain: list[ChainEntryOut]
    flags: list[FlagOut]
    model_params: dict[str, Any] | None
    base_unit: str
    is_discrete: bool
    exposure: dict[str, Any] | None
    data_summary: dict[str, Any] | None
    input_sha256: str | None
    input_batch_ids: list[UUID]
    series_seed: int
    value_kind: Literal["estimated"] = "estimated"
    forecast: list[StoredPointOut]
    windows: list[StoredWindowOut]
    windows_unavailable_reason: str | None


class LatestOut(BaseModel):
    primary: StoredSeriesOut
    baseline: StoredSeriesOut | None


class DifferenceOut(BaseModel):
    field: str
    stored: str | None
    recomputed: str | None


class VerifyOut(BaseModel):
    run_id: UUID
    result: Literal["match", "match_within_tolerance", "mismatch"]
    as_of: datetime
    verified_at: datetime
    platform_differs: bool
    series_compared: int
    relative_tolerance: str
    first_difference: DifferenceOut | None


def _levels(values: tuple[Decimal, ...]) -> dict[str, str]:
    return {label: decimal_str(q) for label, q in zip(LEVEL_LABELS, values, strict=True)}


def _stored_point(p: PointRecord) -> StoredPointOut:
    return StoredPointOut(
        target_date=p.target_date,
        horizon_step=p.horizon_step,
        median_base_qty=decimal_str(p.quantiles[MEDIAN_INDEX]),
        mean_base_qty=decimal_str(p.mean_base_qty),
        quantiles=_levels(p.quantiles),
        distribution_spec=dict(p.distribution_spec),
    )


def _stored_window(w: WindowRecord) -> StoredWindowOut:
    return StoredWindowOut(
        days=w.days,
        mean_base_qty=decimal_str(w.mean_base_qty),
        quantiles=_levels(w.quantiles),
        method=w.method,
        mc_paths=w.mc_paths,
        dependence=w.dependence,
        unsupported_levels=list(w.unsupported_levels),
    )


def _header(run: RunHeader | RunRecord) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "store_id": run.store_id,
        "origin_date": run.origin_date,
        "horizon_days": run.horizon_days,
        "as_of": run.as_of,
        "generated_at": run.generated_at,
        "requested_by": run.requested_by,
        "status": run.status,
        "policy_id": run.policy_id,
        "policy_version": run.policy_version,
        "seed": run.seed,
        "config_sha256": run.config_sha256,
        "request_sha256": run.request_sha256,
        "content_sha256": run.content_sha256,
        "run_sha256": run.run_sha256,
        "code_version": run.code_version,
        "lock_sha256": run.lock_sha256,
        "run_flags": list(run.run_flags),
        "series_requested": run.series_requested,
        "series_produced": run.series_produced,
        "data_origin": run.data_origin,
    }


def _reason_text(code: str | None) -> str | None:
    return None if code is None else REASON_TEXT[ReasonCode(code)]


def _summary(s: SeriesRecord) -> dict[str, Any]:
    return {
        "forecast_id": s.id,
        "product_id": s.product_id,
        "role": s.role,
        "outcome": s.outcome,
        "reason_code": s.reason_code,
        "reason_text": _reason_text(s.reason_code),
        "model_id": s.model_id,
        "model_version": s.model_version,
        "degraded": s.degraded,
        "series_class": s.series_class,
        "output_sha256": s.output_sha256,
        "points": len(s.points),
    }


def _stored_series(found: StoredSeries) -> StoredSeriesOut:
    s = found.series
    return StoredSeriesOut(
        **_summary(s),
        run=RunHeaderOut(**_header(found.run)),
        requested_model=s.requested_model,
        reason_detail=dict(s.reason_detail),
        contributing_conditions=list(s.contributing_conditions),
        fallback_chain=[ChainEntryOut(**c.as_dict()) for c in s.fallback_chain],
        flags=_flags(frozenset(c for c in s.quality_flags if c in FLAGS)),
        model_params=None if s.model_params is None else dict(s.model_params),
        base_unit=s.base_unit,
        is_discrete=s.is_discrete,
        exposure=None if s.exposure is None else dict(s.exposure),
        data_summary=None if s.data_summary is None else dict(s.data_summary),
        input_sha256=s.input_sha256,
        input_batch_ids=list(s.input_batch_ids),
        series_seed=s.series_seed,
        forecast=[_stored_point(p) for p in s.points],
        windows=[_stored_window(w) for w in s.windows],
        windows_unavailable_reason=s.windows_unavailable_reason,
    )


@router.get("/forecast-runs", response_model=RunPageOut)
def list_forecast_runs(
    actor: CurrentActor,
    request: Request,
    store_id: UUID | None = None,
    origin_date: date | None = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RunPageOut:
    page = _service(request).list_runs(
        actor, store_id=store_id, origin_date=origin_date, cursor=cursor, limit=limit
    )
    return RunPageOut(
        items=[RunHeaderOut(**_header(r)) for r in page.items], next_cursor=page.next_cursor
    )


@router.get("/forecast-runs/{run_id}", response_model=RunDetailOut)
def get_forecast_run(run_id: UUID, actor: CurrentActor, request: Request) -> RunDetailOut:
    run = _service(request).get_run(actor, run_id)
    return RunDetailOut(
        **_header(run),
        config=dict(run.config),
        platform=dict(run.platform),
        series=[StoredSeriesSummaryOut(**_summary(s)) for s in run.series],
    )


@router.get("/forecast-runs/{run_id}/series", response_model=list[StoredSeriesSummaryOut])
def list_forecast_run_series(
    run_id: UUID,
    actor: CurrentActor,
    request: Request,
    outcome: Literal["produced", "not_produced"] | None = None,
    reason_code: Annotated[str | None, Query(max_length=64)] = None,
    product_id: UUID | None = None,
) -> list[StoredSeriesSummaryOut]:
    run = _service(request).get_run(actor, run_id)
    return [
        StoredSeriesSummaryOut(**_summary(s))
        for s in run.series
        if (outcome is None or s.outcome == outcome)
        and (reason_code is None or s.reason_code == reason_code)
        and (product_id is None or s.product_id == product_id)
    ]


@router.get("/forecast-series/{forecast_id}", response_model=StoredSeriesOut)
def get_forecast_series(
    forecast_id: UUID, actor: CurrentActor, request: Request
) -> StoredSeriesOut:
    return _stored_series(_service(request).get_series(actor, forecast_id))


@router.get("/forecasts/latest", response_model=LatestOut)
def get_latest_forecast(
    store_id: UUID, product_id: UUID, actor: CurrentActor, request: Request
) -> LatestOut:
    found: LatestForecast = _service(request).latest(actor, store_id, product_id)
    return LatestOut(
        primary=_stored_series(found.primary),
        baseline=None if found.baseline is None else _stored_series(found.baseline),
    )


@router.post("/forecast-runs/{run_id}/verify", response_model=VerifyOut)
def verify_forecast_run(run_id: UUID, actor: CurrentActor, request: Request) -> VerifyOut:
    """Recompute the run at its stored knowledge time and compare (design 7.4). Writes nothing."""
    outcome: VerifyOutcome = _service(request).verify_run(actor, run_id)
    v = outcome.verdict
    diff = v.first_difference
    return VerifyOut(
        run_id=outcome.run_id,
        result=v.result.value,
        as_of=outcome.as_of,
        verified_at=outcome.verified_at,
        platform_differs=v.platform_differs,
        series_compared=v.series_compared,
        relative_tolerance=str(RELATIVE_TOLERANCE),
        first_difference=None
        if diff is None
        else DifferenceOut(field=diff.field, stored=diff.stored, recomputed=diff.recomputed),
    )
