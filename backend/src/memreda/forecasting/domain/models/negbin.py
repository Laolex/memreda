"""``negbin``: Beta-negative-binomial posterior predictive (design 4.4.4; task 14).

Fit, per group ``g`` (the 7 weekdays when each has enough usable days, else one group):

1. weights ``w_s = 2^(-(t - d_s) / H_l)`` by **calendar** distance to the origin ``t``;
   ``n_eff = (sum w)^2 / sum w^2``; tempered total ``W_g = n_eff``;
2. ``m_hat_g = sum w y / sum w`` (weighted Poisson pseudo-ML);
3. one dispersion ``phi_hat`` from the moment condition with leverage factor
   ``k_g = n_eff / (n_eff - 1)``, clipped to ``[0, phi_max]``;
4. level posterior ``p_g ~ Beta(a_g = r W_g, b_g = 1/2 + S_g)`` with ``r = 1 / phi_hat`` and
   ``S_g = W_g m_hat_g`` (Jeffreys prior ``Beta(0, 1/2)``);
5. predictive ``BetaNB(r, a_g, b_g)``; when ``phi_hat < 1e-6`` the Gamma-Poisson limit
   ``NB(A_g = S_g + 1/2, p = W_g / (W_g + 1))``.

``a_g <= 3`` for a group a target day uses is ``heavy_tail_posterior``: the data do not
support a forecast with finite, stable variance. ``negbin_variant = "plugin"`` is Plan B: the
plug-in ``NB2(m_hat_g, phi_hat)`` with ``parameter_uncertainty_ignored``.

Only usable days are read, with their dates (I-F7); masked days have no value and no weight.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray
from scipy import stats
from scipy.special import betaincinv, gammaincinv, gammaln

from memreda.core.random import RandomSource
from memreda.core.random_np import uniform_array
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.eligibility import basic_reasons, matrix
from memreda.forecasting.domain.families import (
    AnyDistribution,
    BetaNegativeBinomial,
    GammaPoissonNB,
)
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastResult,
    ModelFailure,
)
from memreda.forecasting.domain.quantiles import InvalidDistribution, unsupported_levels
from memreda.forecasting.domain.series import SeriesProfile, SeriesView
from memreda.forecasting.domain.windows import (
    MC_PATHS,
    TABLE_MAX_COLUMNS,
    TABLE_TAIL,
    TablePpf,
    WindowDistribution,
    count_ppf,
    to_units,
    windows_from_paths,
)

PHI_ZERO = 1e-6  # below this the Gamma-Poisson limit is used (design 4.4.4)
MIN_LEVEL = 1e-6  # a group mean below this is degenerate_level (design 5.5)
PRIOR_B = 0.5  # Beta(0, 1/2): Jeffreys prior for p with r known
PRIOR_SHAPE = 0.5  # Gamma(1/2, 0): the matching limit prior on the Poisson rate
MIN_A = 3.0


@dataclass(frozen=True, slots=True)
class GroupFit:
    group: int  # weekday 0-6, or -1 for the single group
    n: int
    sum_w: float
    n_eff: float  # = W_g, the tempered weight total
    m_hat: float

    @property
    def tempered_sum(self) -> float:
        """``S_g = sum w' y = W_g * m_hat_g``."""
        return self.n_eff * self.m_hat


@dataclass(frozen=True, slots=True)
class NegbinFit:
    groups: dict[int, GroupFit]
    phi_raw: float
    phi_hat: float
    weekday_groups: bool

    def group_of(self, day: date) -> GroupFit:
        return self.groups[day.weekday() if self.weekday_groups else -1]


class FitFailure(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def fit_group(
    group: int, pairs: list[tuple[date, float]], origin: date, half_life: float
) -> GroupFit:
    weights = [2.0 ** (-(origin - day).days / half_life) for day, _ in pairs]
    sum_w = math.fsum(weights)
    sum_w2 = math.fsum(w * w for w in weights)
    n_eff = sum_w * sum_w / sum_w2
    m_hat = math.fsum(w * y for w, (_, y) in zip(weights, pairs, strict=True)) / sum_w
    if m_hat < MIN_LEVEL:
        raise FitFailure("degenerate_level", f"group {group}: mean below 1e-6")
    if n_eff <= 1.0 + 1e-9:
        raise FitFailure("degenerate_level", f"group {group}: effective sample size <= 1")
    return GroupFit(group, len(pairs), sum_w, n_eff, m_hat)


def dispersion(
    fits: dict[int, GroupFit], grouped: dict[int, list[tuple[date, float]]], origin: date,
    half_life: float,
) -> float:  # fmt: skip
    """``phi_raw = N / D`` (design 4.4.4, step 3). Not clipped here."""
    numerator: list[float] = []
    denominator: list[float] = []
    for g, fit in fits.items():
        k = fit.n_eff / (fit.n_eff - 1.0)
        for day, y in grouped[g]:
            w = 2.0 ** (-(origin - day).days / half_life)
            numerator.append(w * (k * (y - fit.m_hat) ** 2 - fit.m_hat))
        denominator.append(fit.sum_w * fit.m_hat * fit.m_hat)
    return math.fsum(numerator) / math.fsum(denominator)


def fit_negbin(
    pairs: list[tuple[date, float]],
    origin: date,
    *,
    half_life: float,
    weekday_min: int,
    phi_max: float,
) -> NegbinFit:
    """Steps 1-3 on usable ``(date, quantity)`` pairs. Raises ``FitFailure``."""
    by_weekday: dict[int, list[tuple[date, float]]] = {g: [] for g in range(7)}
    for day, y in pairs:
        by_weekday[day.weekday()].append((day, y))
    weekday = all(len(v) >= weekday_min for v in by_weekday.values())
    grouped = by_weekday if weekday else {-1: list(pairs)}
    fits = {g: fit_group(g, v, origin, half_life) for g, v in grouped.items()}
    phi_raw = dispersion(fits, grouped, origin, half_life)
    if not math.isfinite(phi_raw):
        raise FitFailure("numeric_error", "dispersion is not finite")
    return NegbinFit(fits, phi_raw, min(max(phi_raw, 0.0), phi_max), weekday)


def level_posterior(
    r: float, w_total: float, s_total: float, *, prior_a: float = 0.0, prior_b: float = PRIOR_B
) -> tuple[float, float]:
    """``p | data ~ Beta(prior_a + r W, prior_b + S)``: conjugate update with tempered weights.
    The default prior is Jeffreys ``Beta(0, 1/2)``; check V5 passes a proper prior."""
    return prior_a + r * w_total, prior_b + s_total


def rate_posterior(
    w_total: float, s_total: float, *, prior_shape: float = PRIOR_SHAPE, prior_rate: float = 0.0
) -> tuple[float, float]:
    """Gamma-Poisson limit: ``lambda | data ~ Gamma(prior_shape + S, prior_rate + W)``."""
    return prior_shape + s_total, prior_rate + w_total


_FAMILY_FAILURES = {
    "heavy_tail": "heavy_tail_posterior",
    "numeric_range": "numeric_range",
    "numeric_error": "numeric_error",
    "invalid_parameter": "numeric_error",
}


class NegBin:
    model_id: ClassVar[str] = "negbin"
    version: ClassVar[str] = "1"

    def eligibility(
        self, view: SeriesView, profile: SeriesProfile, horizon: int, cfg: ModelConfig
    ) -> Eligibility:
        reasons = basic_reasons(matrix(cfg)[self.model_id], profile, is_discrete=view.is_discrete)
        return Eligibility(not reasons, tuple(reasons))

    def forecast(
        self,
        view: SeriesView,
        profile: SeriesProfile,
        horizon: int,
        cfg: ModelConfig,
        rng: RandomSource,
    ) -> ForecastResult | ModelFailure:
        del profile  # the daily marginals are analytic; windows use the streams of rng
        pairs = [(day, float(value)) for day, value in view.usable()]
        try:
            fit = fit_negbin(
                pairs,
                view.origin,
                half_life=float(cfg.negbin_half_life_days),
                weekday_min=cfg.negbin_weekday_min_usable,
                phi_max=float(cfg.negbin_phi_max),
            )
        except FitFailure as failure:
            return ModelFailure(failure.code, failure.detail)
        targets = [view.origin + timedelta(days=step) for step in range(1, horizon + 1)]
        used = sorted({fit.group_of(day).group for day in targets})
        flags: set[str] = {"dispersion_uncertainty_ignored"}
        built: dict[int, tuple[AnyDistribution, dict[str, Any]]] = {}
        for g in used:
            outcome = _predictive(fit.groups[g], fit.phi_hat, cfg.negbin_variant, flags)
            if isinstance(outcome, ModelFailure):
                return outcome
            built[g] = outcome
        if not fit.weekday_groups:
            flags.add("weekday_groups_disabled")
        if fit.phi_raw < 0:
            flags.add("underdispersed_clamped")
        if fit.phi_raw > float(cfg.negbin_phi_max):
            flags.add("dispersion_clipped")
        if unsupported_levels(math.floor(min(fit.groups[g].n_eff for g in used))):
            flags.add("tail_levels_extrapolated")
        days = tuple(
            DayForecast(day, step, *built[fit.group_of(day).group])
            for step, day in enumerate(targets, start=1)
        )
        params: dict[str, Any] = {
            "variant": cfg.negbin_variant,
            "phi_raw": repr(fit.phi_raw),
            "phi_hat": repr(fit.phi_hat),
            "groups": "weekday" if fit.weekday_groups else "single",
            "half_life_days": cfg.negbin_half_life_days,
            "n_usable": len(pairs),
        }
        if not cfg.windows:
            return ForecastResult(days, params, frozenset(flags))
        try:
            windows = negbin_windows(days, rng)
        except (InvalidDistribution, FloatingPointError) as exc:
            return ModelFailure("numeric_error", f"window simulation: {exc}")
        flags.add("window_mc")
        return ForecastResult(days, params, frozenset(flags), windows)


def _predictive(
    fit: GroupFit, phi_hat: float, variant: str, flags: set[str]
) -> tuple[AnyDistribution, dict[str, Any]] | ModelFailure:
    """The daily predictive of one group, or a typed failure. Adds the flags it implies."""
    base: dict[str, Any] = {
        "group": fit.group,
        "n_usable": fit.n,
        "n_eff": repr(fit.n_eff),
        "m_hat": repr(fit.m_hat),
    }
    try:
        if variant == "plugin":
            flags.add("parameter_uncertainty_ignored")
            if phi_hat < PHI_ZERO:
                flags.add("poisson_gamma_limit")
            phi = max(phi_hat, PHI_ZERO)  # Poisson approximated by a near-zero dispersion
            plug = GammaPoissonNB.from_mean_dispersion(fit.m_hat, phi)
            return plug, {**base, "branch": "plugin_nb2", "phi": repr(phi)}
        if phi_hat < PHI_ZERO:
            flags.add("poisson_gamma_limit")
            shape, rate = rate_posterior(fit.n_eff, fit.tempered_sum)
            limit = GammaPoissonNB(shape, rate)
            return limit, {
                **base,
                "branch": "gamma_poisson",
                "shape": repr(shape),
                "rate": repr(rate),
            }
        r = 1.0 / phi_hat
        a, b = level_posterior(r, fit.n_eff, fit.tempered_sum)
        if not a > MIN_A:
            return ModelFailure(
                "heavy_tail_posterior", f"group {fit.group}: a = {a:.4g} <= 3 (phi {phi_hat:.4g})"
            )
        posterior = BetaNegativeBinomial(r, a, b)
        return posterior, {**base, "branch": "beta_nb", "r": repr(r), "a": repr(a), "b": repr(b)}
    except InvalidDistribution as exc:
        return ModelFailure(_FAMILY_FAILURES.get(exc.code, "numeric_error"), str(exc))


DaySampler = Callable[[NDArray[np.float64]], NDArray[np.float64]]

DEPENDENCE = {
    "beta_nb": "Days of one weekday group share that group's level p_g, drawn once per path "
    "(groups are independent); given p_g, days are independent NB(r, p_g).",
    "gamma_poisson": "Days of one weekday group share that group's rate, drawn once per path "
    "(groups are independent); given the rate, days are independent Poisson.",
    "plugin_nb2": "Days are independent NB2 with the estimated level and dispersion; level "
    "uncertainty is ignored (Plan B).",
}


def _nb_sampler(r: float, p: NDArray[np.float64]) -> DaySampler:
    """Inverse transform of ``NB(r, p_j)`` per path (``p`` may hold one value for all paths)."""
    columns = int(stats.nbinom.ppf(1 - TABLE_TAIL, r, float(p.min()))) + 2

    def library(u: NDArray[np.float64], mask: Any = slice(None)) -> NDArray[np.float64]:
        sub = p if p.size == 1 else p[mask]
        return count_ppf(u, stats.nbinom.ppf, stats.nbinom.cdf, r, sub)

    if columns > TABLE_MAX_COLUMNS:
        return library
    log_p, log_q = np.log(p)[:, None], np.log1p(-p)[:, None]
    return TablePpf(
        lambda k: gammaln(k + r) - gammaln(r) - gammaln(k + 1) + r * log_p + k * log_q,
        columns,
        library,
    )


def _poisson_sampler(lam: NDArray[np.float64]) -> DaySampler:
    columns = int(stats.poisson.ppf(1 - TABLE_TAIL, float(lam.max()))) + 2

    def library(u: NDArray[np.float64], mask: Any = slice(None)) -> NDArray[np.float64]:
        return count_ppf(u, stats.poisson.ppf, stats.poisson.cdf, lam[mask])

    if columns > TABLE_MAX_COLUMNS:
        return library
    log_lam = np.log(lam)[:, None]
    return TablePpf(lambda k: k * log_lam - lam[:, None] - gammaln(k + 1), columns, library)


def group_sampler(dist: AnyDistribution, branch: str, stream: RandomSource, n: int) -> DaySampler:
    """Draw the group's shared parameter once per path; return a day sampler ``u -> y``."""
    if branch == "beta_nb":
        if not isinstance(dist, BetaNegativeBinomial):
            raise InvalidDistribution("window_branch", "beta_nb needs a BetaNegativeBinomial")
        u = uniform_array(stream, 0, n)
        return _nb_sampler(dist.r, np.clip(betaincinv(dist.a, dist.b, u), 1e-12, 1 - 1e-12))
    if not isinstance(dist, GammaPoissonNB):
        raise InvalidDistribution("window_branch", f"{branch} needs a GammaPoissonNB")
    if branch == "gamma_poisson":
        lam = gammaincinv(dist.shape, uniform_array(stream, 0, n)) / dist.rate
        return _poisson_sampler(np.maximum(lam, 1e-300))
    return _nb_sampler(dist.shape, np.array([dist.rate / (dist.rate + 1)]))


def negbin_draws(
    days: tuple[DayForecast, ...], rng: RandomSource, n: int = MC_PATHS
) -> NDArray[np.int64]:
    """``N x H`` daily draws on shared group levels, one group at a time (one table in memory)."""
    draws = np.empty((n, len(days)), dtype=np.int64)
    by_group: dict[int, list[int]] = {}
    for col, day in enumerate(days):
        by_group.setdefault(int(day.derivation["group"]), []).append(col)
    with np.errstate(over="raise", invalid="raise", divide="ignore", under="ignore"):
        for group, cols in sorted(by_group.items()):
            first = days[cols[0]]
            stream = rng.spawn("win", "level", group)
            sampler = group_sampler(first.distribution, first.derivation["branch"], stream, n)
            for col in cols:
                u = uniform_array(rng.spawn("win", "day", days[col].horizon_step), 0, n)
                draws[:, col] = to_units(sampler(u), discrete=True)
    return draws


def negbin_windows(
    days: tuple[DayForecast, ...], rng: RandomSource, n: int = MC_PATHS
) -> tuple[WindowDistribution, ...]:
    return windows_from_paths(
        negbin_draws(days, rng, n),
        daily_means=[d.distribution.mean_exact() for d in days],
        scale=1,
        dependence=DEPENDENCE[days[0].derivation["branch"]],
    )
