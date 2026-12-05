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

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from memreda.application.common import (
    READ_ROLES,
    WRITE_ROLES,
    Conflict,
    Invalid,
    NotFound,
    page_size,
    require_roles,
    resolve_knowledge_time,
)
from memreda.application.forecast_inputs import read_day_inputs, read_exposure
from memreda.application.ingestion import MAX_QUERY_DAYS
from memreda.application.unit_of_work import ForecastingPorts, UnitOfWork
from memreda.application.workspace import TenantNotProvisioned
from memreda.catalog.api import Product, Store
from memreda.core.canonical import canonical_json, canonical_value, sha256_hex
from memreda.core.clock import Clock
from memreda.core.errors import TransactionConflict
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
    DayInput,
    ForecastConfig,
    ForecastModel,
    InvalidConfigDocument,
    ModelConfig,
    Outcome,
    PointRecord,
    Policy,
    ReasonCode,
    RejectedInput,
    ReplayVerdict,
    RoleResult,
    RunAlreadyExists,
    RunHeader,
    RunRecord,
    SeriesForecast,
    SeriesProfile,
    SeriesRecord,
    TrainingSeries,
    UnknownPolicy,
    WindowRecord,
    all_history_exposure,
    build_series,
    compare_runs,
    config_document,
    config_from_canonical,
    config_sha256,
    content_sha256,
    default_registry,
    evaluate_gates,
    fraction_to_decimal6,
    generate_for_series,
    input_sha256,
    output_sha256,
    profile_series,
    reject_series,
    request_sha256,
    run_sha256,
    unsupported_input_result,
)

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
    policy_id: str | None = None  # None: the policy this service runs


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
    windows_unavailable_reason: str | None  # set when this configuration computes no windows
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


@dataclass(frozen=True, slots=True)
class RunRequest:
    """A request to compute and store a forecast run (task 19). ``client_request_id`` is the
    idempotency key: one logical operation per tenant, bound to this body."""

    client_request_id: UUID
    store_id: UUID
    product_ids: tuple[UUID, ...]
    origin_date: date
    horizon_days: int = 14
    as_of: datetime | None = None
    seed: int = 0
    policy_id: str | None = None  # None: the policy this service runs


@dataclass(frozen=True, slots=True)
class RunOutcome:
    run: RunRecord
    created: bool  # False: the stored run of an earlier submission of the same request


class ClientRequestMismatch(Conflict):
    def __init__(self, run_id: UUID) -> None:
        super().__init__(
            "client_request_mismatch",
            "This client_request_id was already used for a different request.",
            run_id=str(run_id),
        )


def _same_request(existing: RunRecord, fingerprint: str) -> RunRecord:
    """The stored run when it answers this exact request; a 409 when the key was reused."""
    if existing.request_sha256 != fingerprint:
        raise ClientRequestMismatch(existing.id)
    return existing


@dataclass(frozen=True, slots=True)
class RunPage:
    items: list[RunHeader]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class StoredSeries:
    run: RunHeader
    series: SeriesRecord


@dataclass(frozen=True, slots=True)
class LatestForecast:
    primary: StoredSeries
    baseline: StoredSeries | None


@dataclass(frozen=True, slots=True)
class VerifyOutcome:
    run_id: UUID
    verdict: ReplayVerdict
    verified_at: datetime
    as_of: datetime


def _run_cursor(run: RunHeader) -> str:
    """An opaque, URL-safe page token (base64url of ``<generated_at>|<id>``)."""
    raw = f"{run.generated_at.isoformat()}|{run.id}"
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii").rstrip("=")


def _parse_run_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
        stamp, _, ident = raw.partition("|")
        at = datetime.fromisoformat(stamp)
        if at.utcoffset() is None:
            raise ValueError("naive")
        return at, UUID(ident)
    except ValueError:  # includes binascii.Error and UnicodeDecodeError
        raise Invalid("invalid_cursor", "The page cursor is not valid") from None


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
        new_id: Callable[[], UUID] = uuid4,
        windows_off_reason: str = "disabled_by_config",
    ) -> None:
        self._new_id = new_id
        self._windows_off_reason = windows_off_reason
        self._uow = uow
        self._clock = clock
        self._meta = run_metadata
        self._policy = policy
        self._fcfg = forecast_config or ForecastConfig()
        self._mcfg = model_config or ModelConfig()
        self._registry = registry or default_registry()

    @property
    def policy_id(self) -> str:
        return self._policy.policy_id

    # ------------------------------------------------------------------ preview
    def preview(self, actor: Actor, request: PreviewRequest) -> PreviewView:
        require_roles(actor, READ_ROLES)
        _validate(request)
        self._check_policy(request.policy_id)
        return self._compute(actor, request)

    def _check_policy(self, policy_id: str | None) -> str:
        if policy_id is not None and policy_id != self._policy.policy_id:
            raise Invalid("unknown_policy", f"this service runs policy {self._policy.policy_id}")
        return self._policy.policy_id

    def create_run(self, actor: Actor, request: RunRequest) -> RunOutcome:
        """Compute with the preview pipeline and store the run in one transaction.

        Idempotent per tenant and ``client_request_id``: a stored run with the same request
        fingerprint is returned without computing anything; another body is a 409. When two
        submissions race, the database keeps one; the loser reads it and compares
        fingerprints the same way.
        """
        require_roles(actor, WRITE_ROLES)
        pipeline = PreviewRequest(
            store_id=request.store_id,
            product_ids=request.product_ids,
            origin_date=request.origin_date,
            horizon_days=request.horizon_days,
            as_of=request.as_of,
            seed=request.seed,
            compare_origins=0,
        )
        _validate(pipeline)
        policy_id = self._check_policy(request.policy_id)
        request = replace(request, policy_id=policy_id)
        fingerprint = request_sha256(
            tenant_id=actor.tenant_id,
            store_id=request.store_id,
            product_ids=request.product_ids,
            origin_date=request.origin_date,
            horizon_days=request.horizon_days,
            as_of=request.as_of,
            seed=request.seed,
            policy_id=policy_id,
        )
        with self._uow.transaction(actor.tenant_id) as tx:
            existing = tx.forecast_runs.find_run_by_client_request(request.client_request_id)
        if existing is not None:
            return RunOutcome(_same_request(existing, fingerprint), created=False)
        record = self._run_record(self._compute(actor, pipeline), request, fingerprint, actor)
        try:
            with self._uow.transaction(actor.tenant_id) as tx:
                tx.forecast_runs.insert_run(record)
        except (RunAlreadyExists, TransactionConflict):
            # Another submission with this key won the insert (or held its lock past the lock
            # timeout). Read what it stored and judge it exactly like a retry.
            with self._uow.transaction(actor.tenant_id) as tx:
                winner = tx.forecast_runs.find_run_by_client_request(request.client_request_id)
            if winner is None:  # nothing was stored after all: report the original error
                raise
            return RunOutcome(_same_request(winner, fingerprint), created=False)
        return RunOutcome(record, created=True)

    # ------------------------------------------------------------------ stored runs: reads
    def list_runs(
        self,
        actor: Actor,
        *,
        store_id: UUID | None,
        origin_date: date | None,
        cursor: str | None,
        limit: int,
    ) -> RunPage:
        require_roles(actor, READ_ROLES)
        before = _parse_run_cursor(cursor)
        size = page_size(limit)
        with self._uow.transaction(actor.tenant_id) as tx:
            if store_id is not None and tx.catalog.get_store(store_id) is None:
                raise NotFound("store")
            items = tx.forecast_runs.list_runs(
                store_id=store_id, origin_date=origin_date, before=before, limit=size
            )
        last = items[-1] if len(items) == size else None
        return RunPage(items, _run_cursor(last) if last is not None else None)

    def get_run(self, actor: Actor, run_id: UUID) -> RunRecord:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            run = tx.forecast_runs.get_run(run_id)
        if run is None:
            raise NotFound("forecast_run")
        return run

    def get_series(self, actor: Actor, forecast_id: UUID) -> StoredSeries:
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            found = tx.forecast_runs.get_series(forecast_id)
        if found is None:
            raise NotFound("forecast_series")
        return StoredSeries(*found)

    def latest(self, actor: Actor, store_id: UUID, product_id: UUID) -> LatestForecast:
        """The newest stored, produced primary forecast of a product, with its baseline."""
        require_roles(actor, READ_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            if tx.catalog.get_store(store_id) is None:
                raise NotFound("store")
            if tx.catalog.get_product(product_id) is None:
                raise NotFound("product")
            ids = tx.forecast_runs.latest_series_ids(store_id, product_id)
            found = {role: tx.forecast_runs.get_series(i) for role, i in ids.items()}
        primary = found.get("primary")
        if primary is None:
            raise NotFound("forecast")
        baseline = found.get("baseline")
        return LatestForecast(
            StoredSeries(*primary), None if baseline is None else StoredSeries(*baseline)
        )

    # ------------------------------------------------------------------ stored runs: replay
    def verify_run(self, actor: Actor, run_id: UUID) -> VerifyOutcome:
        """Recompute a stored run at its stored knowledge time and compare (design 7.4).

        Reads the same observations as of the run's ``as_of`` (I-D11), so later imports do not
        change the answer. Writes nothing.
        """
        require_roles(actor, WRITE_ROLES)
        with self._uow.transaction(actor.tenant_id) as tx:
            stored = tx.forecast_runs.get_run(run_id)
        if stored is None:
            raise NotFound("forecast_run")
        replayer = self._replayer(stored)
        products = tuple(s.product_id for s in stored.series if s.role == "primary")
        pipeline = PreviewRequest(
            store_id=stored.store_id,
            product_ids=products,
            origin_date=stored.origin_date,
            horizon_days=stored.horizon_days,
            as_of=stored.as_of,
            seed=stored.seed,
            compare_origins=0,
        )
        request = RunRequest(
            client_request_id=stored.client_request_id,
            store_id=stored.store_id,
            product_ids=products,
            origin_date=stored.origin_date,
            horizon_days=stored.horizon_days,
            as_of=stored.as_of,
            seed=stored.seed,
            policy_id=stored.policy_id,
        )
        recomputed = replayer._run_record(
            replayer._compute(actor, pipeline), request, stored.request_sha256, actor
        )
        return VerifyOutcome(
            run_id=stored.id,
            verdict=compare_runs(stored, recomputed),
            verified_at=self._clock.now(),
            as_of=stored.as_of,
        )

    def _replayer(self, stored: RunRecord) -> ForecastingService:
        """A service configured exactly as when ``stored`` was computed: its policy, forecast
        and model configuration come from the run's own config document, not from this
        server's current settings, so runs of an earlier policy stay verifiable."""
        try:
            policy = Policy.from_canonical(stored.config["policy"])
            fcfg = config_from_canonical(ForecastConfig, stored.config["forecast"])
            mcfg = config_from_canonical(ModelConfig, stored.config["model"])
        except (KeyError, TypeError, UnknownPolicy, InvalidConfigDocument):
            raise Invalid(
                "policy_unavailable",
                f"this server cannot rebuild the policy or configuration of run {stored.id}",
            ) from None
        missing = sorted(
            m
            for m in (*policy.primary_candidates, *policy.baseline_candidates, *policy.comparators)
            if m not in self._registry
        )
        if missing:
            raise Invalid("policy_unavailable", f"models not available here: {missing}")
        reasons = {
            r
            for r in (s.windows_unavailable_reason for s in stored.series)
            if r is not None and r != "no_joint_distribution"
        }
        return type(self)(
            self._uow,
            self._clock,
            self._meta,
            policy=policy,
            forecast_config=fcfg,
            model_config=mcfg,
            registry=self._registry,
            new_id=self._new_id,
            windows_off_reason=next(iter(reasons), self._windows_off_reason),
        )

    def _run_record(
        self, view: PreviewView, request: RunRequest, fingerprint: str, actor: Actor
    ) -> RunRecord:
        windows_off = None if self._mcfg.windows else self._windows_off_reason
        series: list[SeriesRecord] = []
        for preview in view.series:
            primary = preview.forecast.primary
            series.append(
                _series_record(
                    self._new_id(), preview, primary, preview.primary_output_sha256, windows_off
                )
            )
            baseline = preview.forecast.baseline
            if preview.produced:
                if baseline is None:
                    raise ValueError("a produced primary always has a baseline role result")
                series.append(
                    _series_record(
                        self._new_id(),
                        preview,
                        baseline,
                        preview.baseline_output_sha256,
                        windows_off,
                    )
                )
        primaries = [s for s in series if s.role == "primary"]
        produced = sum(1 for s in primaries if s.outcome == "produced")
        draft = RunRecord(
            id=self._new_id(),
            store_id=view.store.id,
            client_request_id=request.client_request_id,
            origin_date=view.origin_date,
            horizon_days=view.horizon_days,
            as_of=view.as_of,
            generated_at=self._clock.now(),
            requested_by=actor.subject,
            actor_kind=actor.kind.value,
            policy_id=view.policy.policy_id,
            policy_version=view.policy.version,
            config=canonical_value(
                config_document(
                    forecast_config=view.forecast_config,
                    model_config=view.model_config,
                    policy=view.policy,
                    horizon_days=view.horizon_days,
                )
            ),
            config_sha256=view.config_sha256,
            seed=view.seed,
            code_version=view.run_metadata.code_version,
            lock_sha256=view.run_metadata.lock_sha256,
            platform=dict(view.run_metadata.platform),
            run_flags=tuple(view.run_metadata.flags),
            status=view.status,
            series_requested=len(primaries),
            series_produced=produced,
            data_origin=view.tenant.data_origin.value,
            request_sha256=fingerprint,
            content_sha256=view.content_sha256,
            run_sha256="0" * 64,  # replaced below: the run hash excludes itself
            series=tuple(series),
        )
        return replace(draft, run_sha256=run_sha256(draft))

    def _compute(self, actor: Actor, request: PreviewRequest) -> PreviewView:
        """The forecasting pipeline shared by previews and stored runs (I-F22): one read at one
        knowledge time, then pure computation. Callers check roles and validate first."""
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
            by_product = read_day_inputs(
                tx.ingestion, request.store_id, ids, read_start, origin, knowledge
            )
            # The first sale or stock count over ALL history, at the same knowledge time.
            evidence = read_exposure(tx.ingestion, request.store_id, ids, origin, knowledge)
        root = CounterRandom(request.seed)
        previews = tuple(
            self._series_preview(
                product,
                by_product[product.id],
                evidence.get(product.id, (None, None)),
                store=store,
                origin=origin,
                horizon=horizon,
                root=root,
                history_days=request.history_days,
            )
            for product in products
        )
        comparison = (
            self._comparison(products, by_product, evidence, request, read_start, root)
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
            windows_unavailable_reason=None if self._mcfg.windows else self._windows_off_reason,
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
        evidence: tuple[date | None, date | None],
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
            exposure=all_history_exposure(evidence[0], evidence[1], origin),
            config=fcfg,
        )
        if isinstance(built, RejectedInput):
            return SeriesPreview(
                product=product,
                forecast=reject_series(
                    self._policy,
                    unsupported_input_result(built),
                    versions={
                        m: self._registry[m].version for m in self._policy.primary_candidates
                    },
                ),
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
        evidence: Mapping[UUID, tuple[date | None, date | None]],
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
                    first_evidence=evidence.get(product.id, (None, None)),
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


def _series_record(
    forecast_id: UUID,
    preview: SeriesPreview,
    role: RoleResult,
    output_hash: str | None,
    windows_off: str | None,
) -> SeriesRecord:
    """One stored series (design 7.1). JSON fields go through ``canonical_value`` so what is
    stored is exact text and reads back identical (no floats)."""
    result = role.result
    built = preview.series
    exposure = None
    if built is not None:
        info = built.exposure
        exposure = {
            "start": info.start,
            "basis": info.basis.value,
            "policy": info.policy.value,
            "leading_days_masked": info.days_masked,
        }
    if role.requested_model is None:
        raise ValueError("every role names the model it asked for first")
    windows_reason: str | None = None
    if result is not None and result.windows is None:
        windows_reason = windows_off or "no_joint_distribution"
    return SeriesRecord(
        id=forecast_id,
        product_id=preview.product.id,
        role=role.role.value,
        outcome=role.outcome.value,
        reason_code=None if role.reason_code is None else role.reason_code.value,
        reason_detail=canonical_value(dict(role.reason_detail)),
        contributing_conditions=tuple(role.contributing),
        exposure=None if exposure is None else canonical_value(exposure),
        degraded=role.degraded,
        requested_model=role.requested_model,
        model_id=role.model_id,
        model_version=role.model_version,
        model_params=None if result is None else canonical_value(dict(result.params)),
        fallback_chain=role.chain,
        base_unit=preview.product.base_unit.value,
        is_discrete=preview.product.base_unit.is_discrete,
        series_class=None if preview.profile is None else preview.profile.series_class.value,
        data_summary=None
        if preview.profile is None
        else canonical_value(preview.profile.summary(exact=True)),
        quality_flags=tuple(sorted(role.flags)),
        input_sha256=preview.input_sha256,
        input_batch_ids=preview.input_batch_ids,
        series_seed=preview.series_seed,
        output_sha256=output_hash,
        windows_unavailable_reason=windows_reason,
        points=()
        if result is None
        else tuple(
            PointRecord(
                day.target_date,
                day.horizon_step,
                tuple(day.quantiles()),
                fraction_to_decimal6(day.distribution.mean_exact()),
                canonical_value(day.spec()),
            )
            for day in result.days
        ),
        windows=()
        if result is None or result.windows is None
        else tuple(
            WindowRecord(
                w.days,
                w.quantiles,
                w.mean_decimal,
                w.method,
                w.mc_paths,
                w.dependence,
                tuple(str(fraction_to_decimal6(u)) for u in w.unsupported_levels),
            )
            for w in result.windows
        ),
    )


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
