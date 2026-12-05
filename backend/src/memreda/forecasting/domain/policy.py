"""Selection policy, fallback chain and per-series generation (design 4.3, 4.5; I-F11, I-F13).

A policy is a rule, not a performance judgement: an ordered candidate list per role. The
runner tries candidates in order and records every attempt. A model that is ineligible is
never run. A forecast never silently differs from the requested model: if the model used is
not the one requested, ``fallback_used`` (degraded) is set and the chain says why.

``slice_v0`` (the first slice): the primary is ``seasonal_naive``, else ``historical_mean``.
The baseline role is the simpler reference, ``historical_mean`` else ``naive``, never the same
model as the primary.

``rule_v1`` (approved at the task 17 checkpoint, active since task 20a): ``negbin`` for smooth
products in a discrete unit, else ``historical_mean``; the same baseline rule, so the baseline
is ``naive`` when the primary is ``historical_mean``. ``tsb_empirical`` and ``seasonal_naive``
are comparators only. A policy condition that is false records the candidate as
``not_applicable`` with a ``rule:`` reason; the model is not asked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from memreda.core.random import RandomSource
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.flags import is_degraded
from memreda.forecasting.domain.gates import GateResult, Outcome, ReasonCode
from memreda.forecasting.domain.models.base import (
    ForecastModel,
    ForecastResult,
    ModelFailure,
    validate_result,
)
from memreda.forecasting.domain.quantiles import InvalidDistribution
from memreda.forecasting.domain.series import (
    SeriesClass,
    SeriesProfile,
    SeriesView,
    TrainingSeries,
)


class Role(StrEnum):
    PRIMARY = "primary"
    BASELINE = "baseline"


class AttemptStatus(StrEnum):
    """What happened to one candidate of a policy (design 4.5). Four questions are kept apart:
    did a policy condition apply, was the model eligible, was it fitted, was it selected.

    * ``SELECTED``: applicable, eligible, fitted, and its result is the series' forecast.
    * ``INELIGIBLE``: applicable, but the eligibility matrix refused it; not fitted.
    * ``FAILED``: applicable and eligible; fitting returned a typed ``ModelFailure``.
    * ``SKIPPED``: not considered because it is the same model as the primary.
    * ``NOT_APPLICABLE``: a policy condition excluded it (for example the series class is not
      smooth); eligibility was not the reason and it was not fitted.
    * ``NOT_TRIED``: eligible, but after another candidate was selected, so never fitted.
      Only allowed after the selected entry.
    * ``NOT_EVALUATED``: a data gate refused the series (insufficient or unusable evidence),
      so the policy asked no model. All entries or none; only for a not-produced series.

    After the selected entry nothing is fitted: later entries are ``not_tried``,
    ``ineligible``, ``skipped`` or ``not_applicable``, never ``selected`` or ``failed``. Every
    candidate of the role appears once, in policy order.
    """

    SELECTED = "selected"
    INELIGIBLE = "ineligible"
    FAILED = "failed"
    SKIPPED = "skipped"
    NOT_APPLICABLE = "not_applicable"
    NOT_TRIED = "not_tried"
    NOT_EVALUATED = "not_evaluated"


# ---------------------------------------------------------------- policy conditions
# A condition names a rule of the policy, not a property of the model: it is checked before
# the model's own eligibility, and a false condition means "the policy does not ask this model
# for this series". Each returns the reasons it is false; an empty tuple means it holds.


def _discrete_smooth(view: SeriesView, profile: SeriesProfile) -> tuple[str, ...]:
    reasons: list[str] = []
    if not view.is_discrete:
        reasons.append("rule:unit_not_discrete")
    if profile.series_class is not SeriesClass.SMOOTH:
        reasons.append("rule:class_not_smooth")
    return tuple(reasons)


CONDITIONS = {"discrete_smooth": _discrete_smooth}


class UnknownPolicy(ValueError):
    """A stored policy document this code cannot run (unknown condition or malformed)."""


@dataclass(frozen=True, slots=True)
class Policy:
    policy_id: str
    version: str
    primary_candidates: tuple[str, ...]
    baseline_candidates: tuple[str, ...]
    comparators: tuple[str, ...]  # models scored beside the primary in class A comparisons
    # (model_id, condition name): the policy asks that model only where the condition holds
    conditions: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        candidates = {*self.primary_candidates, *self.baseline_candidates}
        for model_id, name in self.conditions:
            if name not in CONDITIONS:
                raise UnknownPolicy(f"unknown policy condition {name!r}")
            if model_id not in candidates:
                raise UnknownPolicy(f"condition {name!r} names {model_id!r}, not a candidate")

    def condition_reasons(
        self, model_id: str, view: SeriesView, profile: SeriesProfile
    ) -> tuple[str, ...]:
        """Why the policy does not ask ``model_id`` for this series; empty when it does."""
        return tuple(
            r
            for m, name in self.conditions
            if m == model_id
            for r in CONDITIONS[name](view, profile)
        )

    def canonical(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "policy_id": self.policy_id,
            "version": self.version,
            "primary_candidates": list(self.primary_candidates),
            "baseline_candidates": list(self.baseline_candidates),
            "comparators": list(self.comparators),
        }
        # Present only when a policy has conditions, so the documents (and every stored config
        # hash) of policies without them stay byte-identical.
        if self.conditions:
            doc["conditions"] = [[m, name] for m, name in self.conditions]
        return doc

    @classmethod
    def from_canonical(cls, doc: Mapping[str, Any]) -> Policy:
        """The policy a stored run used, rebuilt from its canonical document (for replay)."""
        expected = {"policy_id", "version", "primary_candidates", "baseline_candidates",
                    "comparators"}  # fmt: skip
        keys = set(doc)
        if not expected <= keys or keys - expected - {"conditions"}:
            raise UnknownPolicy(f"not a policy document: keys {sorted(keys)}")
        try:
            policy = cls(
                policy_id=str(doc["policy_id"]),
                version=str(doc["version"]),
                primary_candidates=tuple(str(m) for m in doc["primary_candidates"]),
                baseline_candidates=tuple(str(m) for m in doc["baseline_candidates"]),
                comparators=tuple(str(m) for m in doc["comparators"]),
                conditions=tuple((str(m), str(n)) for m, n in doc.get("conditions", [])),
            )
        except (TypeError, ValueError) as exc:
            if isinstance(exc, UnknownPolicy):
                raise
            raise UnknownPolicy(f"not a policy document: {type(exc).__name__}") from None
        if policy.canonical() != dict(doc):
            raise UnknownPolicy("the document does not round-trip exactly")
        return policy


SLICE_V0 = Policy(
    policy_id="slice_v0",
    version="1",
    primary_candidates=("seasonal_naive", "historical_mean"),
    baseline_candidates=("historical_mean", "naive"),
    comparators=("historical_mean", "naive"),
)

RULE_V1 = Policy(
    policy_id="rule_v1",
    version="1",
    primary_candidates=("negbin", "historical_mean"),
    baseline_candidates=("historical_mean", "naive"),
    comparators=("tsb_empirical", "seasonal_naive"),
    conditions=(("negbin", "discrete_smooth"),),
)


@dataclass(frozen=True, slots=True)
class ChainEntry:
    model_id: str
    version: str
    status: AttemptStatus
    reasons: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "version": self.version,
            "status": self.status.value,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class RoleResult:
    role: Role
    outcome: Outcome
    reason_code: ReasonCode | None
    reason_detail: dict[str, Any]
    contributing: tuple[str, ...]
    requested_model: str | None
    model_id: str | None
    model_version: str | None
    chain: tuple[ChainEntry, ...]
    flags: frozenset[str]
    result: ForecastResult | None

    @property
    def degraded(self) -> bool:
        return is_degraded(self.flags)

    @property
    def produced(self) -> bool:
        return self.outcome is Outcome.PRODUCED


@dataclass(frozen=True, slots=True)
class SeriesForecast:
    gate: GateResult
    primary: RoleResult
    baseline: RoleResult | None = field(default=None)


def _not_produced(
    role: Role,
    reason: ReasonCode,
    detail: dict[str, Any],
    contributing: tuple[str, ...],
    requested: str | None,
    chain: tuple[ChainEntry, ...],
    flags: frozenset[str],
) -> RoleResult:
    return RoleResult(
        role,
        Outcome.NOT_PRODUCED,
        reason,
        detail,
        contributing,
        requested,
        None,
        None,
        chain,
        flags,
        None,
    )


@dataclass(frozen=True, slots=True)
class _Context:
    policy: Policy
    registry: Mapping[str, ForecastModel]
    view: SeriesView
    profile: SeriesProfile
    horizon: int
    cfg: ModelConfig
    rng: RandomSource


def _run_role(
    role: Role, candidates: tuple[str, ...], exclude: frozenset[str], ctx: _Context
) -> RoleResult:
    profile = ctx.profile
    not_asked = {m: ctx.policy.condition_reasons(m, ctx.view, profile) for m in candidates}
    usable = [m for m in candidates if m not in exclude and not not_asked[m]]
    requested = usable[0] if usable else None
    chain: list[ChainEntry] = []
    ineligible: dict[str, list[str]] = {}
    failed: dict[str, str] = {}
    base_flags = profile.flags | {"params_default_unvalidated"}

    for model_id in candidates:
        model = ctx.registry[model_id]
        if model_id in exclude:
            chain.append(
                ChainEntry(
                    model_id, model.version, AttemptStatus.SKIPPED, ("same_model_as_primary",)
                )
            )
            continue
        if not_asked[model_id]:
            chain.append(
                ChainEntry(
                    model_id, model.version, AttemptStatus.NOT_APPLICABLE, not_asked[model_id]
                )
            )
            continue
        verdict = model.eligibility(ctx.view, profile, ctx.horizon, ctx.cfg)
        if not verdict.eligible:
            chain.append(
                ChainEntry(model_id, model.version, AttemptStatus.INELIGIBLE, verdict.reasons)
            )
            ineligible[model_id] = list(verdict.reasons)
            continue
        outcome = run_model(
            model, ctx.view, profile, ctx.horizon, ctx.cfg, ctx.rng.spawn(role.value, model_id)
        )
        if isinstance(outcome, ModelFailure):
            code = f"{outcome.code}:{outcome.detail}" if outcome.detail else outcome.code
            chain.append(ChainEntry(model_id, model.version, AttemptStatus.FAILED, (code,)))
            failed[model_id] = code
            continue
        chain.append(ChainEntry(model_id, model.version, AttemptStatus.SELECTED))
        chain.extend(_after_selection(candidates[candidates.index(model_id) + 1 :], exclude, ctx))
        flags = base_flags | outcome.flags
        if model_id != requested:
            flags = flags | {"fallback_used"}
        return RoleResult(
            role,
            Outcome.PRODUCED,
            None,
            {},
            (),
            requested,
            model_id,
            model.version,
            tuple(chain),
            frozenset(flags),
            outcome,
        )

    reason = ReasonCode.MODEL_FAILURE if failed else ReasonCode.MODEL_INELIGIBLE
    detail: dict[str, Any] = {"ineligible": ineligible, "failed": failed}
    return _not_produced(role, reason, detail, (), requested, tuple(chain), base_flags)


def _after_selection(
    rest: tuple[str, ...], exclude: frozenset[str], ctx: _Context
) -> list[ChainEntry]:
    """Candidates after the selected one: recorded with their eligibility, never fitted."""
    entries: list[ChainEntry] = []
    for model_id in rest:
        model = ctx.registry[model_id]
        if model_id in exclude:
            entries.append(
                ChainEntry(
                    model_id, model.version, AttemptStatus.SKIPPED, ("same_model_as_primary",)
                )
            )
            continue
        not_asked = ctx.policy.condition_reasons(model_id, ctx.view, ctx.profile)
        if not_asked:
            entries.append(
                ChainEntry(model_id, model.version, AttemptStatus.NOT_APPLICABLE, not_asked)
            )
            continue
        verdict = model.eligibility(ctx.view, ctx.profile, ctx.horizon, ctx.cfg)
        status = AttemptStatus.NOT_TRIED if verdict.eligible else AttemptStatus.INELIGIBLE
        entries.append(ChainEntry(model_id, model.version, status, verdict.reasons))
    return entries


def run_model(
    model: ForecastModel,
    view: SeriesView,
    profile: SeriesProfile,
    horizon: int,
    cfg: ModelConfig,
    rng: RandomSource,
) -> ForecastResult | ModelFailure:
    """Run one model with failure isolation: any exception or invalid result becomes a
    typed ``ModelFailure`` (I-F13). Public so evaluation scores models exactly as generation runs
    them. The exception class is returned, never its message."""
    try:
        result = model.forecast(view, profile, horizon, cfg, rng)
        if isinstance(result, ModelFailure):
            return result
        validate_result(result, origin=view.origin, horizon=horizon, is_discrete=view.is_discrete)
    except InvalidDistribution as exc:
        return ModelFailure("invalid_result", exc.code)
    except Exception as exc:
        return ModelFailure("unexpected_error", type(exc).__name__)  # class only, never data
    return result


def reject_series(
    policy: Policy,
    gate: GateResult,
    series_flags: frozenset[str] = frozenset(),
    *,
    versions: Mapping[str, str],
) -> SeriesForecast:
    """A series that failed a data gate: unknown demand, no model runs (I-F11, I-F21).

    Also the entry point for gate G0 (``unsupported_input``), where no series could be built.
    """
    if gate.reason is None:
        raise ValueError("reject_series needs a gate result that failed")
    primary = _not_produced(
        Role.PRIMARY,
        gate.reason,
        dict(gate.detail),
        gate.contributing,
        policy.primary_candidates[0],
        tuple(
            ChainEntry(m, versions[m], AttemptStatus.NOT_EVALUATED, (f"gate:{gate.reason.value}",))
            for m in policy.primary_candidates
        ),
        series_flags | {"params_default_unvalidated"},
    )
    return SeriesForecast(gate, primary, None)


def generate_for_series(
    policy: Policy,
    series: TrainingSeries,
    profile: SeriesProfile,
    gate: GateResult,
    *,
    horizon: int,
    model_cfg: ModelConfig,
    rng: RandomSource,
    registry: Mapping[str, ForecastModel],
) -> SeriesForecast:
    """Run the gate result and the policy for one series. Total: always returns a result."""
    if gate.reason is not None:
        versions = {m: registry[m].version for m in policy.primary_candidates}
        return reject_series(policy, gate, profile.flags, versions=versions)

    ctx = _Context(policy, registry, series.view(), profile, horizon, model_cfg, rng)
    primary = _run_role(Role.PRIMARY, policy.primary_candidates, frozenset(), ctx)
    if primary.model_id is None:
        return SeriesForecast(gate, primary, None)
    baseline = _run_role(
        Role.BASELINE, policy.baseline_candidates, frozenset({primary.model_id}), ctx
    )
    if not baseline.produced:
        primary = replace(primary, flags=primary.flags | {"baseline_unavailable"})
    return SeriesForecast(gate, primary, baseline)


class InvalidChain(ValueError):
    """A fallback chain that breaks the contract of ``AttemptStatus``."""


def validate_chain(
    chain: Sequence[ChainEntry],
    *,
    produced: bool,
    model_id: str | None,
    requested_model: str,
    candidates: Sequence[str] | None = None,
) -> None:
    """The rules the database enforces (``forecasting.chain_is_valid``), plus, when the policy's
    ``candidates`` are given, that the chain lists exactly those candidates **in policy order**:
    order is fallback priority, so the chain is an execution history, not a set."""
    if not chain:
        raise InvalidChain("empty chain")
    ids = [entry.model_id for entry in chain]
    if len(set(ids)) != len(ids):
        raise InvalidChain("a candidate appears more than once")
    selected = [i for i, e in enumerate(chain) if e.status is AttemptStatus.SELECTED]
    if len(selected) > 1:
        raise InvalidChain("more than one selected candidate")
    if bool(selected) != produced:
        raise InvalidChain("a produced series has exactly one selected candidate, others none")
    if selected and chain[selected[0]].model_id != model_id:
        raise InvalidChain("the selected candidate is not the series' model")
    after = selected[0] if selected else len(chain)
    fitted = {AttemptStatus.SELECTED, AttemptStatus.FAILED}
    for i, entry in enumerate(chain):
        if entry.status is AttemptStatus.NOT_TRIED and i < after:
            raise InvalidChain(f"{entry.model_id}: not_tried only after the selected entry")
        if i > after and entry.status in fitted:
            raise InvalidChain(f"{entry.model_id}: nothing is fitted after the selected entry")
    gated = [e.status is AttemptStatus.NOT_EVALUATED for e in chain]
    if any(gated) and (not all(gated) or produced):
        raise InvalidChain("not_evaluated is all entries of a not-produced series, or none")
    if requested_model not in ids:
        raise InvalidChain("the requested model is not in the chain")
    if candidates is not None and ids != list(candidates):
        raise InvalidChain(
            f"the chain must list every candidate of the policy once, in order: {list(candidates)}"
        )
