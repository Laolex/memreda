"""``tsb_empirical``: a probabilistic TSB-style model for intermittent sales (design 4.4.5).

Not TSB's point forecast: the same two ingredients define a full daily distribution.

* Occurrence: weights ``v_s = (1 - alpha)^(t - d_s)`` by **calendar** distance to the origin
  ``t`` over usable days; ``S1 = sum v I``, ``S0 = sum v (1 - I)``; posterior
  ``Beta(prior_a + S1, prior_b + S0)``; ``p_tilde = a_p / (a_p + b_p)``. A masked day adds
  nothing, so a gap lowers ``S1 + S0`` and widens the posterior.
* Sizes: the latest ``K`` positive values by date, rank ``j = 0`` most recent, weights
  ``(1 - beta)^j`` per sale **event** (masked days hold no events).
* Daily predictive: ``ZeroInflatedEmpirical(p_tilde, G_tilde)``, the same for every target day.

Everything is exact rational arithmetic: the Fraction weights are scaled by a common power of
the denominator of ``beta`` into integer counts, so the result does not depend on the platform.
"""

from __future__ import annotations

import math
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray
from scipy.special import betaincinv, gammaincinv

from memreda.core.random import RandomSource
from memreda.core.random_np import uniform_array
from memreda.forecasting.domain.config import ModelConfig
from memreda.forecasting.domain.distributions import Empirical
from memreda.forecasting.domain.eligibility import basic_reasons, matrix
from memreda.forecasting.domain.families import ZeroInflatedEmpirical
from memreda.forecasting.domain.models.base import (
    DayForecast,
    Eligibility,
    ForecastResult,
    ModelFailure,
)
from memreda.forecasting.domain.quantiles import LEVELS, InvalidDistribution, fraction_to_decimal6
from memreda.forecasting.domain.series import SeriesProfile, SeriesView
from memreda.forecasting.domain.windows import (
    MC_PATHS,
    WindowDistribution,
    to_units,
    windows_from_paths,
)


def occurrence_counts(view: SeriesView, alpha: Fraction) -> tuple[Fraction, Fraction]:
    """``(S1, S0)``: calendar-discounted counts of usable days with and without sales."""
    keep = 1 - alpha
    s1 = s0 = Fraction(0)
    for day, value in view.usable():
        weight = keep ** (view.origin - day).days
        if value > 0:
            s1 += weight
        else:
            s0 += weight
    return s1, s0


def size_distribution(view: SeriesView, beta: Fraction, max_sizes: int) -> Empirical | None:
    """``G_tilde`` over the latest ``max_sizes`` positive values, weights ``(1 - beta)^rank``.

    With ``beta = p/q`` the weight of rank ``j`` among ``n`` is ``(q-p)^j q^(n-1-j)`` after
    multiplying every weight by ``q^(n-1)``: exact integers, equal values merged.
    """
    positives = [value for _, value in view.usable() if value > 0][-max_sizes:]
    if not positives:
        return None
    n = len(positives)
    keep, scale = beta.denominator - beta.numerator, beta.denominator
    counts: dict[Decimal, int] = {}
    for rank, value in enumerate(reversed(positives)):  # rank 0 is the most recent
        counts[value] = counts.get(value, 0) + keep**rank * scale ** (n - 1 - rank)
    ordered = sorted(counts)
    return Empirical(tuple(ordered), tuple(counts[v] for v in ordered))


class TsbEmpirical:
    model_id: ClassVar[str] = "tsb_empirical"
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
        s1, s0 = occurrence_counts(view, cfg.tsb_alpha)
        a_p, b_p = cfg.tsb_prior_a + s1, cfg.tsb_prior_b + s0
        p_tilde = a_p / (a_p + b_p)
        sizes = size_distribution(view, cfg.tsb_beta, cfg.tsb_max_sizes)
        if sizes is None:
            return ModelFailure("degenerate_level", "no positive size in the history")
        n_sizes = min(profile.n_positive, cfg.tsb_max_sizes)
        if n_sizes < cfg.tsb_min_positive:
            return ModelFailure("degenerate_level", f"{n_sizes} positive sizes, need 3")
        try:
            daily = ZeroInflatedEmpirical(p_tilde, sizes)
        except InvalidDistribution as exc:
            return ModelFailure("numeric_error", str(exc))
        flags = {"weekday_effect_not_modelled"}
        if profile.n_positive < cfg.tsb_few_events:
            flags.add("few_demand_events")
        if daily.quantile(LEVELS[-1]) == sizes.values[-1]:
            flags.add("size_support_limited")
        derivation: dict[str, Any] = {
            "p_tilde": str(fraction_to_decimal6(p_tilde)),
            "occurrence_weight": str(fraction_to_decimal6(s1 + s0)),
            "n_sizes": n_sizes,
            "distinct_sizes": len(sizes.values),
        }
        days = tuple(
            DayForecast(view.origin + timedelta(days=step), step, daily, derivation)
            for step in range(1, horizon + 1)
        )
        params: dict[str, Any] = {
            "alpha": str(cfg.tsb_alpha),
            "beta": str(cfg.tsb_beta),
            "prior": [str(cfg.tsb_prior_a), str(cfg.tsb_prior_b)],
            "max_sizes": cfg.tsb_max_sizes,
            "p_tilde": str(fraction_to_decimal6(p_tilde)),
        }
        if not cfg.windows:
            return ForecastResult(days, params, frozenset(flags))
        kappa = effective_sizes(n_sizes, cfg.tsb_beta)
        try:
            windows = tsb_windows(daily, (a_p, b_p), kappa, days, rng, discrete=view.is_discrete)
        except (InvalidDistribution, FloatingPointError) as exc:
            return ModelFailure("numeric_error", f"window simulation: {exc}")
        flags.add("window_mc")
        return ForecastResult(days, params, frozenset(flags), windows)


DEPENDENCE = (
    "All days share the occurrence probability p ~ Beta(a_p, b_p) and the size weights "
    "pi ~ Dirichlet(kappa * omega), drawn once per path; given them, days are independent."
)


def effective_sizes(n_events: int, beta: Fraction) -> float:
    """``kappa = 1 / sum omega_j^2`` over the event weights ``omega_j ~ (1 - beta)^j``."""
    keep = float(1 - beta)
    weights = [keep**j for j in range(n_events)]
    total = math.fsum(weights)
    return total * total / math.fsum(w * w for w in weights)


def tsb_draws(
    daily: ZeroInflatedEmpirical,
    posterior: tuple[Fraction, Fraction],
    kappa: float,
    days: tuple[DayForecast, ...],
    rng: RandomSource,
    *,
    discrete: bool,
    n: int = MC_PATHS,
) -> NDArray[np.int64]:
    """Design 4.4.5, cumulative demand: shared ``(p_j, pi_j)`` per path, one uniform per day."""
    a_p, b_p = (float(x) for x in posterior)
    sizes = daily.sizes
    omega = np.array([c / sizes.total for c in sizes.counts], dtype=np.float64)
    conc = kappa * omega
    with np.errstate(over="raise", invalid="raise", divide="ignore", under="ignore"):
        p = betaincinv(a_p, b_p, uniform_array(rng.spawn("win", "level", 0), 0, n))
        log_g = np.empty((n, len(conc)))
        for i, c in enumerate(conc):  # Gamma(c) = Gamma(c + 1) * U^(1/c), in log space
            g = gammaincinv(c + 1.0, uniform_array(rng.spawn("win", "size", i), 0, n))
            boost = np.log(uniform_array(rng.spawn("win", "size_boost", i), 0, n)) / c
            log_g[:, i] = np.log(g) + boost
        log_g -= log_g.max(axis=1, keepdims=True)
        pi = np.exp(log_g)
        cum = np.cumsum(pi / pi.sum(axis=1, keepdims=True), axis=1)
        values = to_units(np.array([float(v) for v in sizes.values]), discrete=discrete)
        draws = np.empty((n, len(days)), dtype=np.int64)
        for col, day in enumerate(days):
            u = uniform_array(rng.spawn("win", "day", day.horizon_step), 0, n)
            sale = u > 1.0 - p
            level = (u - (1.0 - p)) / np.where(sale, p, 1.0)
            index = np.minimum((cum < level[:, None]).sum(axis=1), len(conc) - 1)
            draws[:, col] = np.where(sale, values[index], 0)
    if not np.all(np.isfinite(p)) or not np.all(np.isfinite(cum)):
        raise InvalidDistribution("numeric_error", "non-finite window parameters")
    return draws


def tsb_windows(
    daily: ZeroInflatedEmpirical,
    posterior: tuple[Fraction, Fraction],
    kappa: float,
    days: tuple[DayForecast, ...],
    rng: RandomSource,
    *,
    discrete: bool,
    n: int = MC_PATHS,
) -> tuple[WindowDistribution, ...]:
    return windows_from_paths(
        tsb_draws(daily, posterior, kappa, days, rng, discrete=discrete, n=n),
        daily_means=[d.distribution.mean_exact() for d in days],
        scale=1 if discrete else 10**6,
        dependence=DEPENDENCE,
    )
