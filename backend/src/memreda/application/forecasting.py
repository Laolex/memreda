"""Forecast preview: compute a forecast on request and store nothing (design 8.4a; I-F22).

One read, at one fixed knowledge time ``K``, under the store's shared lock (the same discipline
as ``daily_sales``, so an in-flight commit is waited for and a later one can never be seen).
Everything else is pure computation outside the transaction: calendar-complete series, gates,
the policy, an optional class A comparison, and hashes. A preview is a recomputable,
content-addressed artifact, not a record: repeating the request with the same ``as_of`` gives
the same ``content_sha256``.

Every requested product gets exactly one result, whatever its outcome (I-F18). A product that
cannot be forecast is *unknown demand*: it is never forecast as zero and never dropped.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from memreda.application.common import (
    READ_ROLES,
    Invalid,
    NotFound,
    require_roles,
    resolve_knowledge_time,
)
from memreda.application.ingestion import MAX_QUERY_DAYS
from memreda.application.unit_of_work import ForecastingPorts, UnitOfWork
from memreda.application.workspace import TenantNotProvisioned
from memreda.catalog.api import Product, Store
from memreda.core.canonical import canonical_json, sha256_hex
from memreda.core.clock import Clock
from memreda.core.identity import Actor
from memreda.core.random import MAX_SEED, CounterRandom
from memreda.core.runmeta import RunMetadata
from memreda.core.tenancy import Tenant
from memreda.evaluation.api import (
    ClassAReport,
    RollingResult,
    build_class_a_report,
    evaluate_series,
    rolling_origins,
)
from memreda.forecasting.api import (
    MAX_HORIZON_DAYS,
    SLICE_V0,
    Censoring,
    DayInput,
    ForecastConfig,
    ForecastModel,
    ModelConfig,
    Outcome,
    Policy,
    ReasonCode,
    RejectedInput,
    RoleResult,
    SeriesForecast,
    SeriesProfile,
    TrainingSeries,
    build_series,
    config_sha256,
    content_sha256,
    default_registry,
    evaluate_gates,
    generate_for_series,
    input_sha256,
    output_sha256,
    profile_series,
    reject_series,
    unsupported_input_result,
    window_only_exposure,
)
from memreda.forecasting.api import InputStatus as ForecastInputStatus
from memreda.ingestion.api import fold_daily_sales

MAX_PREVIEW_PRODUCTS = 20
MAX_COMPARE_ORIGINS = 8
MAX_COMPARE_SPACING_DAYS = 28
# Products x comparison origins. Set from measurements (tasks.md, task 6): on a slow
# development laptop 20 products x 8 origins x 28 days took about 36 s; this cap keeps the
# worst allowed preview near 20 s there. Raise it only after measuring again.
MAX_COMPARE_FOLDS = 80
DEFAULT_HISTORY_DAYS = 120
COMPARISON_RESAMPLES = 1000  # smaller than the batch default: a preview is interactive
# A preview bootstraps the pooled comparison only. Every other slice keeps its exact point
# skill and says the interval was not computed. Measured on a development machine: with
# intervals on every slice a 20-product, 4-origin preview took about 18 s; see tasks.md.
PREVIEW_INTERVAL_SLICES = frozenset({"pooled"})


@dataclass(frozen=True, slots=True)
class PreviewRequest:
    store_id: UUID
    product_ids: tuple[UUID, ...]
    origin_date: date
    horizon_days: int = 14
    as_of: datetime | None = None
    seed: int = 0
    compare_origins: int = 4
    compare_spacing_days: int = 7
    history_days: int = DEFAULT_HISTORY_DAYS


@dataclass(frozen=True, slots=True)
class HistoryDay:
    date: date
    state: str
    quantity: Decimal | None
    censoring: str
    from_coverage: bool


@dataclass(frozen=True, slots=True)
class SeriesPreview:
    product: Product
    forecast: SeriesForecast
    profile: SeriesProfile | None  # None only for gate G0, where no series could be built
    series: TrainingSeries | None
    input_sha256: str | None
    input_batch_ids: tuple[UUID, ...]
    primary_output_sha256: str | None
    baseline_output_sha256: str | None
    series_seed: int
    history: tuple[HistoryDay, ...]

    @property
    def produced(self) -> bool:
        return self.forecast.primary.outcome is Outcome.PRODUCED


@dataclass(frozen=True, slots=True)
class PreviewView:
    store: Store
    tenant: Tenant
    origin_date: date
    horizon_days: int
    as_of: datetime
    seed: int
    policy: Policy
    forecast_config: ForecastConfig
    model_config: ModelConfig
    config_sha256: str
    content_sha256: str
    run_metadata: RunMetadata
    series: tuple[SeriesPreview, ...]
    comparison: ClassAReport | None
    comparison_sha256: str | None
    compare_origins: int
    compare_spacing_days: int

    @property
    def status(self) -> str:
        return "completed" if all(s.produced for s in self.series) else "completed_with_failures"


def _validate(request: PreviewRequest) -> None:
    if not 1 <= request.horizon_days <= MAX_HORIZON_DAYS:
        raise Invalid("invalid_horizon", f"horizon_days must be between 1 and {MAX_HORIZON_DAYS}")
    if not 1 <= len(request.product_ids) <= MAX_PREVIEW_PRODUCTS:
        raise Invalid("invalid_product_list", f"1-{MAX_PREVIEW_PRODUCTS} products per preview")
    if len(set(request.product_ids)) != len(request.product_ids):
        raise Invalid("duplicate_product", "each product may be requested once")
    if not 0 <= request.compare_origins <= MAX_COMPARE_ORIGINS:
        raise Invalid("invalid_comparison", f"compare origins must be 0-{MAX_COMPARE_ORIGINS}")
    if not 1 <= request.compare_spacing_days <= MAX_COMPARE_SPACING_DAYS:
        raise Invalid("invalid_comparison", f"spacing must be 1-{MAX_COMPARE_SPACING_DAYS} days")
    folds = len(request.product_ids) * request.compare_origins
    if folds > MAX_COMPARE_FOLDS:
        raise Invalid(
            "preview_comparison_too_large",
            f"{len(request.product_ids)} products x {request.compare_origins} comparison origins "
            f"= {folds}; at most {MAX_COMPARE_FOLDS}. Use fewer products or origins.",
        )
    if not 0 <= request.seed <= MAX_SEED:
        raise Invalid("invalid_seed", f"seed must be between 0 and {MAX_SEED}")
    if not 1 <= request.history_days <= MAX_QUERY_DAYS:
        raise Invalid("invalid_history_days", f"history_days must be 1-{MAX_QUERY_DAYS}")


class ForecastingService:
    def __init__(
        self,
        uow: UnitOfWork[ForecastingPorts],
        clock: Clock,
        run_metadata: RunMetadata,
        *,
        policy: Policy = SLICE_V0,
        forecast_config: ForecastConfig | None = None,
        model_config: ModelConfig | None = None,
        registry: Mapping[str, ForecastModel] | None = None,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._meta = run_metadata
        self._policy = policy
        self._fcfg = forecast_config or ForecastConfig()
        self._mcfg = model_config or ModelConfig()
        self._registry = registry or default_registry()

    # ------------------------------------------------------------------ preview
    def preview(self, actor: Actor, request: PreviewRequest) -> PreviewView:
        require_roles(actor, READ_ROLES)
        _validate(request)
        now = self._clock.now()
        knowledge = resolve_knowledge_time(now, request.as_of)
        origin, horizon = request.origin_date, request.horizon_days
        fcfg = self._fcfg
        extra = (
            horizon + request.compare_spacing_days * (request.compare_origins - 1)
            if request.compare_origins
            else 0
        )
        span = fcfg.window_days + extra
        if span > MAX_QUERY_DAYS:
            raise Invalid(
                "preview_range_too_long",
                f"the window ({fcfg.window_days} days) plus the comparison ({extra} days) "
                f"needs {span} days; at most {MAX_QUERY_DAYS} can be read",
            )
        read_start = origin - timedelta(days=span - 1)
        ids = list(request.product_ids)

        with self._uow.transaction(actor.tenant_id) as tx:
            tenant = tx.tenants.get()
            if tenant is None:
                raise TenantNotProvisioned()
            store = tx.catalog.get_store(request.store_id)
            if store is None:
                raise NotFound("store")
            products: list[Product] = []
            for product_id in ids:
                product = tx.catalog.get_product(product_id)
                if product is None:
                    raise NotFound("product")
                products.append(product)
            today = now.astimezone(ZoneInfo(store.timezone)).date()
            if origin >= today:
                raise Invalid(
                    "origin_not_completed",
                    f"origin_date must be before the store's current date ({today.isoformat()})",
                )
            # Shared lock before any observation query: waits for an in-flight commit or
            # retraction of this store, then READ COMMITTED gives a fresh snapshot (I-D11).
            tx.ingestion.lock_store(request.store_id, exclusive=False)
            claims = tx.ingestion.coverage_batches_as_of(
                request.store_id, read_start, origin, knowledge
            )
            entries = fold_daily_sales(
                product_ids=ids,
                start=read_start,
                end=origin,
                aggregates=tx.ingestion.sales_aggregates(
                    request.store_id, ids, read_start, origin, knowledge
                ),
                coverage=[(s, e) for s, e, _ in claims],
                coverage_batches=claims,
                inventory=tx.ingestion.inventory_evidence(
                    request.store_id, ids, read_start, origin, knowledge
                ),
            )

        by_product: dict[UUID, list[DayInput]] = defaultdict(list)
        for entry in entries:
            by_product[entry.product_id].append(
                DayInput(
                    date=entry.business_date,
                    status=ForecastInputStatus(entry.status.value),
                    quantity=entry.quantity_base_qty,
                    censoring=Censoring(entry.censoring.value),
                    snapshots=entry.inventory_snapshots,
                    zero_on_hand_snapshots=entry.zero_on_hand_snapshots,
                    batch_ids=tuple(entry.batch_ids),
                    coverage_batch_id=entry.coverage_batch_id,
                )
            )

        root = CounterRandom(request.seed)
        previews = tuple(
            self._series_preview(
                product,
                by_product[product.id],
                store=store,
                origin=origin,
                horizon=horizon,
                root=root,
                history_days=request.history_days,
            )
            for product in products
        )
        comparison = (
            self._comparison(products, by_product, previews, request, read_start, root)
            if request.compare_origins
            else None
        )
        config_hash = config_sha256(
            forecast_config=fcfg,
            model_config=self._mcfg,
            policy=self._policy,
            horizon_days=horizon,
        )
        as_of_utc = knowledge.astimezone(ZoneInfo("UTC")).isoformat()
        content_hash = content_sha256(
            store_id=request.store_id,
            origin=origin,
            horizon_days=horizon,
            as_of_utc_iso=as_of_utc,
            seed=request.seed,
            config_hash=config_hash,
            series=[
                (
                    p.product.id,
                    p.forecast.primary.outcome.value,
                    None
                    if p.forecast.primary.reason_code is None
                    else p.forecast.primary.reason_code.value,
                    p.input_sha256,
                    p.primary_output_sha256,
                    p.baseline_output_sha256,
                )
                for p in previews
            ],
        )
        return PreviewView(
            store=store,
            tenant=tenant,
            origin_date=origin,
            horizon_days=horizon,
            as_of=knowledge,
            seed=request.seed,
            policy=self._policy,
            forecast_config=fcfg,
            model_config=self._mcfg,
            config_sha256=config_hash,
            content_sha256=content_hash,
            run_metadata=self._meta,
            series=previews,
            comparison=comparison,
            comparison_sha256=None
            if comparison is None
            else sha256_hex(canonical_json(comparison.as_dict())),
            compare_origins=request.compare_origins,
            compare_spacing_days=request.compare_spacing_days,
        )

    # ------------------------------------------------------------------ pure helpers
    def _series_preview(
        self,
        product: Product,
        days: list[DayInput],
        *,
        store: Store,
        origin: date,
        horizon: int,
        root: CounterRandom,
        history_days: int,
    ) -> SeriesPreview:
        fcfg = self._fcfg
        window = days[-fcfg.window_days :]
        rng = root.spawn(str(store.id), str(product.id))
        batch_ids = tuple(sorted({b for d in window for b in d.batch_ids}, key=str))
        built = build_series(
            window,
            origin=origin,
            base_unit=product.base_unit.value,
            is_discrete=product.base_unit.is_discrete,
            exposure=window_only_exposure(window),
            config=fcfg,
        )
        if isinstance(built, RejectedInput):
            return SeriesPreview(
                product=product,
                forecast=reject_series(self._policy, unsupported_input_result(built)),
                profile=None,
                series=None,
                input_sha256=None,
                input_batch_ids=batch_ids,
                primary_output_sha256=None,
                baseline_output_sha256=None,
                series_seed=rng.seed,
                history=(),
            )
        profile = profile_series(built, fcfg)
        gate = evaluate_gates(profile, fcfg)
        forecast = generate_for_series(
            self._policy,
            built,
            profile,
            gate,
            horizon=horizon,
            model_cfg=self._mcfg,
            rng=rng,
            registry=self._registry,
        )
        return SeriesPreview(
            product=product,
            forecast=forecast,
            profile=profile,
            series=built,
            input_sha256=input_sha256(
                built, store_id=store.id, product_id=product.id, horizon_days=horizon
            ),
            input_batch_ids=built.input_batch_ids(),
            primary_output_sha256=_output_hash(forecast.primary),
            baseline_output_sha256=None
            if forecast.baseline is None
            else _output_hash(forecast.baseline),
            series_seed=rng.seed,
            history=tuple(
                HistoryDay(d.date, d.state.value, d.value, d.censoring.value, d.from_coverage)
                for d in built.days[-history_days:]
            ),
        )

    def _comparison(
        self,
        products: list[Product],
        by_product: Mapping[UUID, list[DayInput]],
        previews: tuple[SeriesPreview, ...],
        request: PreviewRequest,
        read_start: date,
        root: CounterRandom,
    ) -> ClassAReport:
        policy = self._policy
        models = tuple(
            dict.fromkeys(
                (*policy.primary_candidates, *policy.baseline_candidates, *policy.comparators)
            )
        )
        origins = rolling_origins(
            read_start,
            request.origin_date,
            horizon=request.horizon_days,
            spacing=request.compare_spacing_days,
            n_origins=request.compare_origins,
        )
        results: list[RollingResult] = []
        for product in products:
            results.append(
                evaluate_series(
                    by_product[product.id],
                    series_key=str(product.id),
                    base_unit=product.base_unit.value,
                    is_discrete=product.base_unit.is_discrete,
                    origins=origins,
                    horizon=request.horizon_days,
                    models=models,
                    registry=self._registry,
                    forecast_cfg=self._fcfg,
                    model_cfg=self._mcfg,
                    rng=root.spawn("evaluation", str(product.id)),
                )
            )
        return build_class_a_report(
            results,
            models=models,
            baseline_id=policy.baseline_candidates[0],
            horizon=request.horizon_days,
            spacing=request.compare_spacing_days,
            rng=root.spawn("report"),
            n_resamples=COMPARISON_RESAMPLES,
            interval_slices=PREVIEW_INTERVAL_SLICES,
        )


def _output_hash(role: RoleResult) -> str | None:
    if role.result is None:
        return None
    if role.model_id is None or role.model_version is None:
        raise ValueError("a produced result names its model")
    return output_sha256(role.result, model_id=role.model_id, model_version=role.model_version)


__all__ = [
    "DEFAULT_HISTORY_DAYS",
    "MAX_COMPARE_FOLDS",
    "MAX_COMPARE_ORIGINS",
    "MAX_PREVIEW_PRODUCTS",
    "ForecastingService",
    "HistoryDay",
    "PreviewRequest",
    "PreviewView",
    "ReasonCode",
    "SeriesPreview",
]
