"""Backtests of the forecast policy (oracle-forecasting task 12; I-E1, I-E5, I-E11).

Nothing is stored: a backtest is computed on request, like a preview (storage is task 21).

* **Class A** (statistical rolling origin): one read of history at the knowledge time ``K``,
  folds cut from it. Optimistic with respect to knowledge time (L-E1).
* **Class B** (knowledge-time replay): for origin ``t`` the training data is read as known at
  ``K_t`` (06:00 store time the morning after ``t``), and actuals as known at ``A_t`` (one week
  after the last target day). An origin whose history was mostly recorded later is
  unreconstructable: it is left out and counted, and if none is left the request is refused.
  A class B request is never answered with class A results (I-E11).

All reads happen in one transaction under the store's shared lock, at knowledge times no later
than ``K``, so the same request gives the same answer for ever (I-D11).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from uuid import UUID
from zoneinfo import ZoneInfo

from memreda.application.common import (
    WRITE_ROLES,
    Invalid,
    NotFound,
    require_roles,
    resolve_knowledge_time,
)
from memreda.application.forecast_inputs import read_day_inputs, read_exposure
from memreda.application.unit_of_work import ForecastingPorts, UnitOfWork
from memreda.application.workspace import TenantNotProvisioned
from memreda.catalog.api import Product, Store
from memreda.core.clock import Clock
from memreda.core.identity import Actor
from memreda.core.random import MAX_SEED, CounterRandom
from memreda.core.tenancy import Tenant
from memreda.evaluation.api import (
    MIN_SCORED_POINTS,
    BacktestReport,
    Comparison,
    EvidenceClass,
    FoldData,
    RollingResult,
    ScoredTarget,
    build_report,
    class_a_header,
    class_b_header,
    compare_models,
    evaluate_folds,
    evaluate_series,
)
from memreda.forecasting.api import (
    SLICE_V0,
    DayInput,
    ForecastConfig,
    ForecastModel,
    InputStatus,
    ModelConfig,
    Policy,
    PreExposurePolicy,
    all_history_exposure,
    config_sha256,
    default_registry,
)

MAX_BACKTEST_PRODUCTS = 50
MAX_BACKTEST_ORIGINS = 26
# products x origins. Measured on a development machine with synthetic data (tasks.md, task 12):
# 400 folds took 41 s (class A), 53 s (class B) and 81 s (policy comparison, two runs), about
# 0.1-0.13 s per fold. 160 keeps a synchronous request near 30 s at worst until backtests run as
# stored jobs (task 21).
MAX_BACKTEST_FOLDS = 160
BACKTEST_RESAMPLES = 1000
DEFAULT_ORIGIN_LAG = timedelta(hours=6)  # class B: 06:00 store time the morning after the origin
DEFAULT_MATURITY = timedelta(days=7)  # class B: actuals as known a week after the last target
DEFAULT_MIN_KNOWN_FRACTION = Fraction(4, 5)  # D-F18, a placeholder

REASON_UNRECONSTRUCTABLE = "knowledge_time_unreconstructable"
REASON_NOT_MATURE = "actuals_not_mature"


@dataclass(frozen=True, slots=True)
class BacktestRequest:
    store_id: UUID
    product_ids: tuple[UUID, ...]
    evidence_class: EvidenceClass = EvidenceClass.A_STATISTICAL_ROLLING_ORIGIN
    horizon_days: int = 14
    n_origins: int = 8
    spacing_days: int = 7
    last_origin: date | None = None  # default: the latest origin whose targets can be scored
    as_of: datetime | None = None
    seed: int = 0
    pre_exposure_policy: PreExposurePolicy | None = None  # default: the configured policy
    origin_lag: timedelta = DEFAULT_ORIGIN_LAG
    maturity: timedelta = DEFAULT_MATURITY
    min_known_fraction: Fraction = DEFAULT_MIN_KNOWN_FRACTION


@dataclass(frozen=True, slots=True)
class BacktestRun:
    report: BacktestReport
    results: tuple[RollingResult, ...]
    as_of: datetime
    origins: tuple[date, ...]
    pre_exposure_policy: PreExposurePolicy
    config_sha256: str
    store: Store
    tenant: Tenant

    def as_dict(self) -> dict[str, object]:
        return {
            "as_of": self.as_of.isoformat(),
            "data_origin": self.tenant.data_origin.value,
            "store": {"id": str(self.store.id), "code": self.store.code},
            "origins": [o.isoformat() for o in self.origins],
            "pre_exposure_policy": self.pre_exposure_policy.value,
            "config_sha256": self.config_sha256,
            **self.report.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class PolicyComparison:
    """The same backtest under ``mask`` and ``keep`` (D-F2), and keep scored against mask."""

    mask: BacktestRun
    keep: BacktestRun
    keep_vs_mask: dict[str, Comparison]

    def as_dict(self) -> dict[str, object]:
        return {
            "question": "pre_exposure_policy: keep versus mask (D-F2)",
            "evidence_class": self.mask.report.header.evidence_class.value,
            "data_origin": self.mask.tenant.data_origin.value,
            "keep_vs_mask": {m: c.as_dict() for m, c in self.keep_vs_mask.items()},
            "mask": self.mask.as_dict(),
            "keep": self.keep.as_dict(),
        }


def _validate(request: BacktestRequest) -> None:
    if not 1 <= request.horizon_days <= 28:
        raise Invalid("invalid_horizon", "horizon_days must be between 1 and 28")
    if not 1 <= len(request.product_ids) <= MAX_BACKTEST_PRODUCTS:
        raise Invalid("invalid_product_list", f"1-{MAX_BACKTEST_PRODUCTS} products per backtest")
    if len(set(request.product_ids)) != len(request.product_ids):
        raise Invalid("duplicate_product", "each product may be requested once")
    if not 1 <= request.n_origins <= MAX_BACKTEST_ORIGINS:
        raise Invalid("invalid_origins", f"1-{MAX_BACKTEST_ORIGINS} origins")
    if not 1 <= request.spacing_days <= 28:
        raise Invalid("invalid_origins", "origin spacing must be 1-28 days")
    folds = len(request.product_ids) * request.n_origins
    if folds > MAX_BACKTEST_FOLDS:
        raise Invalid(
            "backtest_too_large",
            f"{len(request.product_ids)} products x {request.n_origins} origins = {folds}; "
            f"at most {MAX_BACKTEST_FOLDS}",
        )
    if not 0 <= request.seed <= MAX_SEED:
        raise Invalid("invalid_seed", f"seed must be between 0 and {MAX_SEED}")
    if not 0 < request.min_known_fraction <= 1:
        raise Invalid("invalid_known_fraction", "min_known_fraction must be in (0, 1]")
    if not timedelta(0) <= request.origin_lag <= timedelta(hours=24):
        raise Invalid("invalid_origin_lag", "origin_lag must be 0-24 hours")
    if not timedelta(0) <= request.maturity <= timedelta(days=60):
        raise Invalid("invalid_maturity", "maturity must be 0-60 days")


def local_instant(day: date, timezone: str, offset: timedelta) -> datetime:
    """Midnight starting ``day`` in the store's time zone, plus ``offset``, in UTC."""
    return (datetime.combine(day, time(0), tzinfo=ZoneInfo(timezone)) + offset).astimezone(UTC)


def _known(days: list[DayInput]) -> int:
    return sum(1 for d in days if d.status is not InputStatus.MISSING)


def _targets(results: tuple[RollingResult, ...], model_id: str) -> list[ScoredTarget]:
    return [t for r in results for t in r.targets if t.model_id == model_id]


class BacktestService:
    def __init__(
        self,
        uow: UnitOfWork[ForecastingPorts],
        clock: Clock,
        *,
        policy: Policy = SLICE_V0,
        forecast_config: ForecastConfig | None = None,
        model_config: ModelConfig | None = None,
        registry: Mapping[str, ForecastModel] | None = None,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._policy = policy
        self._fcfg = forecast_config or ForecastConfig()
        self._mcfg = model_config or ModelConfig()
        self._registry = registry or default_registry()

    @property
    def models(self) -> tuple[str, ...]:
        p = self._policy
        return tuple(dict.fromkeys((*p.primary_candidates, *p.baseline_candidates, *p.comparators)))

    def backtest(self, actor: Actor, request: BacktestRequest) -> BacktestRun:
        require_roles(actor, WRITE_ROLES)
        _validate(request)
        knowledge = resolve_knowledge_time(self._clock.now(), request.as_of)
        fcfg = self._fcfg
        if request.pre_exposure_policy is not None:
            fcfg = replace(fcfg, pre_exposure_policy=request.pre_exposure_policy)
        return self._run(actor, request, knowledge, fcfg)

    def compare_exposure_policies(self, actor: Actor, request: BacktestRequest) -> PolicyComparison:
        """The same request under ``mask`` and ``keep``, at one knowledge time, and keep scored
        against mask on identical targets (I-E9). Evidence for decision D-F2, never a claim."""
        require_roles(actor, WRITE_ROLES)
        _validate(request)
        knowledge = resolve_knowledge_time(self._clock.now(), request.as_of)
        runs = {
            policy: self._run(
                actor, request, knowledge, replace(self._fcfg, pre_exposure_policy=policy)
            )
            for policy in (PreExposurePolicy.MASK, PreExposurePolicy.KEEP)
        }
        mask, keep = runs[PreExposurePolicy.MASK], runs[PreExposurePolicy.KEEP]
        root = CounterRandom(request.seed)
        comparisons = {
            model: compare_models(
                _targets(keep.results, model),
                _targets(mask.results, model),
                model_id=f"{model}@keep",
                baseline_id=f"{model}@mask",
                horizon=request.horizon_days,
                spacing=request.spacing_days,
                rng=root.spawn("policy", model),
                n_resamples=BACKTEST_RESAMPLES,
                min_points=MIN_SCORED_POINTS,
            )
            for model in self.models
        }
        return PolicyComparison(mask, keep, comparisons)

    # ------------------------------------------------------------------ the run
    def _run(
        self, actor: Actor, request: BacktestRequest, knowledge: datetime, fcfg: ForecastConfig
    ) -> BacktestRun:
        horizon = request.horizon_days
        class_b = request.evidence_class is EvidenceClass.B_KNOWLEDGE_TIME_REPLAY
        if request.evidence_class is EvidenceClass.C_PROSPECTIVE:
            raise Invalid(
                "unsupported_evidence_class", "prospective scores come from stored forecasts"
            )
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
            tx.ingestion.lock_store(request.store_id, exclusive=False)
            extent = tx.ingestion.observed_extent(request.store_id, knowledge)
            if extent is None:
                raise Invalid("no_history", "the store has no committed sales as of this time")
            today = knowledge.astimezone(ZoneInfo(store.timezone)).date()
            last = request.last_origin
            if last is None:
                last = extent[1] - timedelta(days=horizon)
                if class_b:
                    mature = today - timedelta(days=horizon + 1 + request.maturity.days)
                    last = min(last, mature)
            if last + timedelta(days=horizon) >= today:
                raise Invalid("targets_in_future", "every target day must be before today")
            origins = sorted(
                last - timedelta(days=request.spacing_days * k) for k in range(request.n_origins)
            )
            if class_b:
                results, excluded, knowledge_rows = self._class_b(
                    tx, store, products, origins, request, knowledge, fcfg
                )
            else:
                results = self._class_a(tx, store, products, origins, request, knowledge, fcfg)
                excluded, knowledge_rows = {}, ()
        root = CounterRandom(request.seed)
        report = build_report(
            results,
            models=self.models,
            baseline_id=self._policy.baseline_candidates[0],
            horizon=horizon,
            spacing=request.spacing_days,
            rng=root.spawn("report"),
            n_resamples=BACKTEST_RESAMPLES,
            header=class_b_header() if class_b else class_a_header(),
            excluded_origins=excluded,
            origin_knowledge=knowledge_rows,
        )
        return BacktestRun(
            report=report,
            results=tuple(results),
            as_of=knowledge,
            origins=tuple(origins),
            pre_exposure_policy=fcfg.pre_exposure_policy,
            config_sha256=config_sha256(
                forecast_config=fcfg,
                model_config=self._mcfg,
                policy=self._policy,
                horizon_days=horizon,
            ),
            store=store,
            tenant=tenant,
        )

    def _class_a(
        self,
        tx: ForecastingPorts,
        store: Store,
        products: list[Product],
        origins: list[date],
        request: BacktestRequest,
        knowledge: datetime,
        fcfg: ForecastConfig,
    ) -> list[RollingResult]:
        ids = [p.id for p in products]
        start = origins[0] - timedelta(days=fcfg.window_days - 1)
        end = origins[-1] + timedelta(days=request.horizon_days)
        days = read_day_inputs(tx.ingestion, store.id, ids, start, end, knowledge)
        evidence = read_exposure(tx.ingestion, store.id, ids, origins[-1], knowledge)
        root = CounterRandom(request.seed)
        return [
            evaluate_series(
                days[p.id],
                series_key=str(p.id),
                base_unit=p.base_unit.value,
                is_discrete=p.base_unit.is_discrete,
                origins=origins,
                horizon=request.horizon_days,
                models=self.models,
                registry=self._registry,
                forecast_cfg=fcfg,
                model_cfg=self._mcfg,
                rng=root.spawn("evaluation", str(p.id)),
                first_evidence=evidence.get(p.id, (None, None)),
            )
            for p in products
        ]

    def _class_b(
        self,
        tx: ForecastingPorts,
        store: Store,
        products: list[Product],
        origins: list[date],
        request: BacktestRequest,
        knowledge: datetime,
        fcfg: ForecastConfig,
    ) -> tuple[list[RollingResult], dict[str, int], tuple[dict[str, object], ...]]:
        ids = [p.id for p in products]
        horizon, window = request.horizon_days, fcfg.window_days
        # What is known now about every training window, to measure how much was known then.
        now_days = read_day_inputs(
            tx.ingestion,
            store.id,
            ids,
            origins[0] - timedelta(days=window - 1),
            origins[-1],
            knowledge,
        )
        folds: dict[UUID, list[FoldData]] = {p: [] for p in ids}
        excluded: dict[str, int] = {}
        rows: list[dict[str, object]] = []
        for origin in origins:
            k_origin = local_instant(origin + timedelta(days=1), store.timezone, request.origin_lag)
            k_actuals = local_instant(
                origin + timedelta(days=horizon + 1), store.timezone, request.maturity
            )
            row: dict[str, object] = {
                "origin": origin.isoformat(),
                "knowledge_time": k_origin.isoformat(),
                "actuals_as_of": k_actuals.isoformat(),
            }
            if k_actuals > knowledge:  # also covers k_origin: the actuals come later
                excluded[REASON_NOT_MATURE] = excluded.get(REASON_NOT_MATURE, 0) + 1
                rows.append(
                    {**row, "known_fraction": None, "included": False, "reason": REASON_NOT_MATURE}
                )
                continue
            start = origin - timedelta(days=window - 1)
            train = read_day_inputs(tx.ingestion, store.id, ids, start, origin, k_origin)
            known_then = sum(_known(train[p]) for p in ids)
            known_now = sum(
                _known([d for d in now_days[p] if start <= d.date <= origin]) for p in ids
            )
            fraction = Fraction(known_then, known_now) if known_now else None
            shown = None if fraction is None else f"{float(fraction):.4f}"
            if fraction is not None and fraction < request.min_known_fraction:
                excluded[REASON_UNRECONSTRUCTABLE] = excluded.get(REASON_UNRECONSTRUCTABLE, 0) + 1
                rows.append(
                    {
                        **row,
                        "known_fraction": shown,
                        "included": False,
                        "reason": REASON_UNRECONSTRUCTABLE,
                    }
                )
                continue
            actuals = read_day_inputs(
                tx.ingestion, store.id, ids, origin + timedelta(days=1),
                origin + timedelta(days=horizon), k_actuals,
            )  # fmt: skip
            evidence = read_exposure(tx.ingestion, store.id, ids, origin, k_origin)
            for p in ids:
                first_sale, first_stock = evidence.get(p, (None, None))
                folds[p].append(
                    FoldData(
                        origin,
                        train[p],
                        {d.date: d for d in actuals[p]},
                        all_history_exposure(first_sale, first_stock, origin),
                    )
                )
            rows.append({**row, "known_fraction": shown, "included": True, "reason": None})
        if not any(folds[p] for p in ids):
            code = (
                REASON_UNRECONSTRUCTABLE
                if REASON_UNRECONSTRUCTABLE in excluded
                else "no_scorable_origin"
            )
            raise Invalid(
                code,
                "no origin can be replayed as it was known at the time "
                f"({', '.join(f'{k}: {v}' for k, v in sorted(excluded.items()))}). "
                "Knowledge-time replay needs data that was uploaded as it arrived; "
                "use evidence class A (optimistic) for history that was loaded at once.",
                excluded_origins=excluded,
            )
        root = CounterRandom(request.seed)
        results = [
            evaluate_folds(
                folds[p.id],
                series_key=str(p.id),
                base_unit=p.base_unit.value,
                is_discrete=p.base_unit.is_discrete,
                horizon=horizon,
                models=self.models,
                registry=self._registry,
                forecast_cfg=fcfg,
                model_cfg=self._mcfg,
                rng=root.spawn("evaluation", str(p.id)),
            )
            for p in products
        ]
        return results, excluded, tuple(rows)
