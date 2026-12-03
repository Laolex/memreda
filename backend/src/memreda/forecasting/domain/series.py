"""Calendar-indexed training series (design 3.2, 3.3; I-F1, I-F7, I-F8, I-F20).

A series is a function of calendar dates. Every date of the window is present with a state.
A missing, censored or pre-exposure day is a *state of its date*, never an absent row:
no operation removes a date, compresses the axis, changes a lag, shifts a weekday or
moves the alignment of targets. Models receive usable values only together with their dates
(``SeriesView``), never as a bare array.

Pure: no clock, no I/O, no randomness, no float arithmetic on quantities. Classification
uses exact rationals, so the cut-offs ADI 1.32 and CV² 0.49 are compared without rounding.
"""

from __future__ import annotations

import itertools
from collections.abc import Hashable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Any, Protocol
from uuid import UUID

from memreda.core.decimal import decimal_str
from memreda.forecasting.domain.config import (
    MAX_WINDOW_DAYS,
    ForecastConfig,
    PreExposurePolicy,
    to_fraction,
)
from memreda.forecasting.domain.quantiles import fraction_to_decimal6

CODE_NEGATIVE_QUANTITY = "negative_quantity"
CODE_QUANTITY_ABOVE_LIMIT = "quantity_above_limit"
CODE_NON_INTEGER_DISCRETE = "non_integer_discrete_quantity"


class SeriesContractError(ValueError):
    """The caller broke the series contract (a defect upstream, not a data problem)."""


class InputStatus(StrEnum):
    """Same values as the daily-sales read model; the application layer maps them."""

    OBSERVED = "observed"
    OBSERVED_ZERO = "observed_zero"
    MISSING = "missing"


class Censoring(StrEnum):
    POSSIBLY_CENSORED = "possibly_censored"
    NO_STOCKOUT_OBSERVED = "no_stockout_observed"
    NO_INVENTORY_EVIDENCE = "no_inventory_evidence"


class DayState(StrEnum):
    USABLE_POSITIVE = "usable_positive"
    USABLE_ZERO = "usable_zero"
    MASKED_MISSING = "masked_missing"
    MASKED_CENSORED = "masked_censored"
    MASKED_PRE_EXPOSURE = "masked_pre_exposure"

    @property
    def usable(self) -> bool:
        return self in (DayState.USABLE_POSITIVE, DayState.USABLE_ZERO)

    @property
    def known(self) -> bool:
        """Usable, or censored: data exists for the day even though it cannot be used."""
        return self.usable or self is DayState.MASKED_CENSORED


class ExposureBasis(StrEnum):
    ALL_HISTORY = "all_history"
    WINDOW_ONLY = "window_only"


class SeriesClass(StrEnum):
    SMOOTH = "smooth"
    ERRATIC = "erratic"
    INTERMITTENT = "intermittent"
    LUMPY = "lumpy"
    NO_DEMAND_OBSERVED = "no_demand_observed"
    UNCLASSIFIED = "unclassified"  # no usable day at all


@dataclass(frozen=True, slots=True)
class DayInput:
    """One date of the daily-sales read, without any interpretation."""

    date: date
    status: InputStatus
    quantity: Decimal | None
    censoring: Censoring
    snapshots: int = 0
    zero_on_hand_snapshots: int = 0
    batch_ids: tuple[UUID, ...] = ()
    coverage_batch_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ExposureEvidence:
    """Earliest date with evidence the product was sellable (an upper bound on its start).

    SKU age is not known and is never inferred (I-F20). ``first_evidence_date`` comes only
    from a positive sale or a positive on-hand snapshot.
    """

    first_evidence_date: date | None
    basis: ExposureBasis


@dataclass(frozen=True, slots=True)
class ExposureInfo:
    start: date | None
    basis: ExposureBasis
    policy: PreExposurePolicy
    days_masked: int


@dataclass(frozen=True, slots=True)
class SeriesDay:
    date: date
    state: DayState
    value: Decimal | None  # None for every masked state; never 0 for a masked day
    censoring: Censoring
    from_coverage: bool  # usable zero created by a coverage claim, not by a zero row
    batch_ids: tuple[UUID, ...] = ()
    coverage_batch_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RejectedInput:
    """Gate G0: the data violates the contract (``unsupported_input``)."""

    codes: tuple[str, ...]
    first_date: date


# ---------------------------------------------------------------- series and views
@dataclass(frozen=True, slots=True)
class TrainingSeries:
    origin: date
    base_unit: str
    is_discrete: bool
    days: tuple[SeriesDay, ...]
    exposure: ExposureInfo

    def __post_init__(self) -> None:
        if not self.days:
            raise SeriesContractError("a series needs at least one day")
        if len(self.days) > MAX_WINDOW_DAYS:
            raise SeriesContractError(f"at most {MAX_WINDOW_DAYS} days")
        # I-F1: a date after the origin cannot exist, and the series ends on the origin.
        if self.days[-1].date != self.origin:
            raise SeriesContractError("the last date of a series is its origin")
        for previous, day in zip(self.days, self.days[1:], strict=False):
            if day.date != previous.date + timedelta(days=1):
                raise SeriesContractError("dates must be consecutive and unique")
        for day in self.days:
            if day.state.usable:
                if day.value is None or day.value < 0:
                    raise SeriesContractError("a usable day carries a nonnegative number")
                if self.is_discrete and day.value != day.value.to_integral_value():
                    raise SeriesContractError("a discrete product holds whole quantities")
                if (day.state is DayState.USABLE_POSITIVE) != (day.value > 0):
                    raise SeriesContractError("usable state must match the value")
            elif day.value is not None:
                raise SeriesContractError("a masked day carries no number (I-F7)")

    @property
    def window_start(self) -> date:
        return self.days[0].date

    def view(self) -> DenseSeriesView:
        return DenseSeriesView(self)

    def sparse_view(self) -> SparseSeriesView:
        """The same series as a sparse, dated list of usable values."""
        values = tuple((d.date, d.value) for d in self.days if d.value is not None)
        return SparseSeriesView(self.window_start, self.origin, self.is_discrete, values)

    def input_batch_ids(self) -> tuple[UUID, ...]:
        """Every batch that contributed to any date, including coverage claims."""
        found: set[UUID] = set()
        for day in self.days:
            found.update(day.batch_ids)
            if day.coverage_batch_id is not None:
                found.add(day.coverage_batch_id)
        return tuple(sorted(found, key=str))


class SeriesView(Protocol):
    """What a model may ask of a series. Everything is expressed in calendar dates."""

    @property
    def window_start(self) -> date: ...
    @property
    def origin(self) -> date: ...
    @property
    def is_discrete(self) -> bool: ...
    @property
    def n_usable(self) -> int: ...

    def usable(self) -> Iterator[tuple[date, Decimal]]:
        """Usable (date, value) pairs in date order."""
        ...

    def value_on(self, day: date) -> Decimal | None:
        """The value if the date is usable, else ``None`` (never 0 for a masked day)."""
        ...

    def lag_pairs(self, lag: int) -> list[tuple[date, Decimal, Decimal]]:
        """``(d, y(d), y(d + lag))`` for every date where both are usable."""
        ...

    def days_since(self, day: date) -> int: ...

    def weekday_groups(self) -> dict[int, tuple[tuple[date, Decimal], ...]]:
        """Usable pairs grouped by ``date.weekday()`` (Monday is 0)."""
        ...

    @property
    def memo(self) -> dict[Hashable, Any]:
        """Scratch space for data derived from this series, shared by every model that reads it.

        A view is immutable, so anything computed from it is valid for its lifetime. Models use
        it to compute residuals once per lag instead of once per model and per stage.
        """
        ...


class DenseSeriesView:
    """A slot per date: positions are found from the calendar, never counted."""

    def __init__(self, series: TrainingSeries) -> None:
        self._days = series.days
        self._start = series.window_start
        self._origin = series.origin
        self._discrete = series.is_discrete
        self._lags: dict[int, tuple[tuple[date, Decimal, Decimal], ...]] = {}
        self._memo: dict[Hashable, Any] = {}

    @property
    def memo(self) -> dict[Hashable, Any]:
        return self._memo

    @property
    def window_start(self) -> date:
        return self._start

    @property
    def origin(self) -> date:
        return self._origin

    @property
    def is_discrete(self) -> bool:
        return self._discrete

    @property
    def n_usable(self) -> int:
        return sum(1 for d in self._days if d.value is not None)

    def usable(self) -> Iterator[tuple[date, Decimal]]:
        for day in self._days:
            if day.value is not None:
                yield day.date, day.value

    def value_on(self, day: date) -> Decimal | None:
        index = (day - self._start).days
        if not 0 <= index < len(self._days):
            return None
        return self._days[index].value

    def lag_pairs(self, lag: int) -> list[tuple[date, Decimal, Decimal]]:
        if lag < 1:
            raise ValueError("lag must be at least 1 day")
        found = self._lags.get(lag)
        if found is None:
            pairs: list[tuple[date, Decimal, Decimal]] = []
            for index, day in enumerate(self._days):
                later = index + lag
                if day.value is not None and later < len(self._days):
                    other = self._days[later].value
                    if other is not None:
                        pairs.append((day.date, day.value, other))
            found = tuple(pairs)
            self._lags[lag] = found
        return list(found)  # a copy: the cached pairs are never exposed to mutation

    def days_since(self, day: date) -> int:
        return (self._origin - day).days

    def weekday_groups(self) -> dict[int, tuple[tuple[date, Decimal], ...]]:
        return _group_by_weekday(self.usable())


class SparseSeriesView:
    """Window bounds plus a sorted dated list of usable values. Equivalent to the dense view."""

    def __init__(
        self,
        window_start: date,
        origin: date,
        is_discrete: bool,
        values: Sequence[tuple[date, Decimal]],
    ) -> None:
        ordered = tuple(sorted(values, key=lambda pair: pair[0]))
        if len({d for d, _ in ordered}) != len(ordered):
            raise SeriesContractError("duplicate dates in a sparse series")
        if ordered and (ordered[0][0] < window_start or ordered[-1][0] > origin):
            raise SeriesContractError("a sparse value lies outside the window")
        self._start, self._origin, self._discrete = window_start, origin, is_discrete
        self._values = ordered
        self._by_date = dict(ordered)
        self._lags: dict[int, tuple[tuple[date, Decimal, Decimal], ...]] = {}
        self._memo: dict[Hashable, Any] = {}

    @property
    def memo(self) -> dict[Hashable, Any]:
        return self._memo

    @property
    def window_start(self) -> date:
        return self._start

    @property
    def origin(self) -> date:
        return self._origin

    @property
    def is_discrete(self) -> bool:
        return self._discrete

    @property
    def n_usable(self) -> int:
        return len(self._values)

    def usable(self) -> Iterator[tuple[date, Decimal]]:
        return iter(self._values)

    def value_on(self, day: date) -> Decimal | None:
        return self._by_date.get(day)

    def lag_pairs(self, lag: int) -> list[tuple[date, Decimal, Decimal]]:
        if lag < 1:
            raise ValueError("lag must be at least 1 day")
        found = self._lags.get(lag)
        if found is None:
            delta = timedelta(days=lag)
            found = tuple(
                (d, v, self._by_date[d + delta])
                for d, v in self._values
                if d + delta in self._by_date
            )
            self._lags[lag] = found
        return list(found)

    def days_since(self, day: date) -> int:
        return (self._origin - day).days

    def weekday_groups(self) -> dict[int, tuple[tuple[date, Decimal], ...]]:
        return _group_by_weekday(iter(self._values))


def _group_by_weekday(
    pairs: Iterator[tuple[date, Decimal]],
) -> dict[int, tuple[tuple[date, Decimal], ...]]:
    groups: dict[int, list[tuple[date, Decimal]]] = {}
    for day, value in pairs:
        groups.setdefault(day.weekday(), []).append((day, value))
    return {k: tuple(v) for k, v in sorted(groups.items())}


# ---------------------------------------------------------------- construction
def window_only_exposure(days: Sequence[DayInput]) -> ExposureEvidence:
    """Exposure evidence from the window alone (first slice). Flagged as degraded when used.

    The earliest date with a positive sale or a positive on-hand snapshot. Censored days
    count: sales on them are still evidence the product was sellable.
    """
    found: date | None = None
    for day in days:
        positive_sale = day.quantity is not None and day.quantity > 0
        positive_stock = day.snapshots > day.zero_on_hand_snapshots
        if positive_sale or positive_stock:
            found = day.date if found is None else min(found, day.date)
    return ExposureEvidence(found, ExposureBasis.WINDOW_ONLY)


def all_history_exposure(
    first_positive_sale: date | None, first_positive_stock: date | None, origin: date
) -> ExposureEvidence:
    """Exposure evidence from all history (design 3.3, I-F20).

    The earlier of the first positive sale and the first positive stock count, ignoring any date
    after ``origin``: a fold of a backtest must not learn that a product sold later (I-F1). Both
    inputs are upper bounds on when the product started selling; neither is a listing date.
    """
    known = [
        d for d in (first_positive_sale, first_positive_stock) if d is not None and d <= origin
    ]
    return ExposureEvidence(min(known) if known else None, ExposureBasis.ALL_HISTORY)


def build_series(
    days: Sequence[DayInput],
    *,
    origin: date,
    base_unit: str,
    is_discrete: bool,
    exposure: ExposureEvidence,
    config: ForecastConfig,
) -> TrainingSeries | RejectedInput:
    """Assign a state to every date. Never removes, reorders or renumbers a date.

    Raises ``SeriesContractError`` for caller defects (gaps, duplicates, wrong end date,
    inconsistent day records). Returns ``RejectedInput`` (gate G0) for data that breaks the
    data contract: negative or over-limit quantities, fractions for a discrete unit.
    """
    _check_structure(days, origin)
    rejected = _check_data_contract(days, is_discrete, config)
    if rejected is not None:
        return rejected

    start = days[0].date
    evidence = exposure.first_evidence_date
    if evidence is not None and evidence > origin:
        raise SeriesContractError("exposure evidence cannot lie after the origin")
    if evidence is not None:
        for day in days:
            if day.date < evidence and day.quantity is not None and day.quantity > 0:
                raise SeriesContractError("a positive sale lies before the exposure start")

    mask_before = (
        evidence
        if config.pre_exposure_policy is PreExposurePolicy.MASK
        and evidence is not None
        and evidence > start
        else None
    )
    built: list[SeriesDay] = []
    masked = 0
    for day in days:
        state, value = _initial_state(day)
        # Precedence: censored, then pre-exposure, then the status-derived state.
        if mask_before is not None and day.date < mask_before and state is DayState.USABLE_ZERO:
            state, value = DayState.MASKED_PRE_EXPOSURE, None
            masked += 1
        built.append(
            SeriesDay(
                date=day.date,
                state=state,
                value=value,
                censoring=day.censoring,
                from_coverage=day.status is InputStatus.OBSERVED_ZERO
                and state is DayState.USABLE_ZERO,
                batch_ids=day.batch_ids,
                coverage_batch_id=day.coverage_batch_id,
            )
        )
    return TrainingSeries(
        origin=origin,
        base_unit=base_unit,
        is_discrete=is_discrete,
        days=tuple(built),
        exposure=ExposureInfo(evidence, exposure.basis, config.pre_exposure_policy, masked),
    )


def _initial_state(day: DayInput) -> tuple[DayState, Decimal | None]:
    if day.censoring is Censoring.POSSIBLY_CENSORED:
        return DayState.MASKED_CENSORED, None  # the quantity is dropped here (I-F8)
    if day.status is InputStatus.MISSING:
        return DayState.MASKED_MISSING, None
    if day.quantity is None:  # excluded by _check_structure; defensive
        raise SeriesContractError("an observed day needs a quantity")
    if day.quantity > 0:
        return DayState.USABLE_POSITIVE, day.quantity
    return DayState.USABLE_ZERO, Decimal(0)


def _check_structure(days: Sequence[DayInput], origin: date) -> None:
    if not days:
        raise SeriesContractError("a series needs at least one day")
    if len(days) > MAX_WINDOW_DAYS:
        raise SeriesContractError(f"at most {MAX_WINDOW_DAYS} days")
    if days[-1].date != origin:
        raise SeriesContractError("the last date must be the origin")
    for previous, day in itertools.pairwise(days):
        if day.date != previous.date + timedelta(days=1):
            raise SeriesContractError("dates must be consecutive, unique and ascending")
    for day in days:
        missing = day.status is InputStatus.MISSING
        if missing and day.quantity is not None:
            raise SeriesContractError("a missing day carries no quantity")
        if not missing and day.quantity is None:
            raise SeriesContractError("an observed day needs a quantity")
        if day.quantity is not None and not day.quantity.is_finite():
            raise SeriesContractError("quantities must be finite")


def _check_data_contract(
    days: Sequence[DayInput], is_discrete: bool, config: ForecastConfig
) -> RejectedInput | None:
    codes: set[str] = set()
    first: date | None = None
    for day in days:
        q = day.quantity
        if q is None:
            continue
        found: str | None = None
        if q < 0:
            found = CODE_NEGATIVE_QUANTITY
        elif q > config.max_quantity:
            found = CODE_QUANTITY_ABOVE_LIMIT
        elif is_discrete and q != q.to_integral_value():
            found = CODE_NON_INTEGER_DISCRETE
        if found is not None:
            codes.add(found)
            first = day.date if first is None else first
    if codes and first is not None:
        return RejectedInput(tuple(sorted(codes)), first)
    return None


# ---------------------------------------------------------------- profile
@dataclass(frozen=True, slots=True)
class SeriesProfile:
    origin: date
    window_start: date
    window_days: int
    n_usable: int
    n_positive: int
    n_zero: int
    n_missing: int
    n_censored: int
    n_pre_exposure: int
    n_known: int
    span: int  # days from the first known date to the origin, inclusive
    first_known: date | None
    last_usable: date | None
    last_positive: date | None
    recent_days: int
    recent_known: int
    recent_usable: int
    recent_masked: int
    adi: Fraction | None
    cv2: Fraction | None
    series_class: SeriesClass
    zero_from_coverage_share: Fraction | None
    no_inventory_evidence_share: Fraction | None
    median_interval_days: Fraction | None
    days_since_last_positive: int | None
    exposure: ExposureInfo
    flags: frozenset[str] = field(default_factory=frozenset)

    def summary(self, *, exact: bool = False) -> dict[str, object]:
        """JSON-safe data summary. Ratios are display values (rounded), not used in logic.

        ``exact=True`` renders each ratio as 6-decimal text (``fraction_to_decimal6``) instead
        of a float, for stored records whose JSON must be exact (task 19).
        """

        def ratio(value: Fraction | None) -> float | str | None:
            if value is None:
                return None
            if exact:
                return decimal_str(fraction_to_decimal6(value))
            return round(float(value), 6)

        return {
            "window_days": self.window_days,
            "n_usable": self.n_usable,
            "n_positive": self.n_positive,
            "n_zero": self.n_zero,
            "n_missing": self.n_missing,
            "n_censored": self.n_censored,
            "n_pre_exposure": self.n_pre_exposure,
            "span_days": self.span,
            "recent_days": self.recent_days,
            "recent_usable": self.recent_usable,
            "adi": ratio(self.adi),
            "cv2": ratio(self.cv2),
            "series_class": self.series_class.value,
            "zero_from_coverage_share": ratio(self.zero_from_coverage_share),
            "no_inventory_evidence_share": ratio(self.no_inventory_evidence_share),
            "last_positive_date": None
            if self.last_positive is None
            else self.last_positive.isoformat(),
            "days_since_last_positive": self.days_since_last_positive,
            "exposure_start": None
            if self.exposure.start is None
            else self.exposure.start.isoformat(),
            "exposure_basis": self.exposure.basis.value,
            "pre_exposure_policy": self.exposure.policy.value,
            "leading_days_masked": self.exposure.days_masked,
        }


def classify(
    n_usable: int, positives: Sequence[Decimal], config: ForecastConfig
) -> tuple[SeriesClass, Fraction | None, Fraction | None]:
    """Syntetos-Boylan class with exact rationals. Returns (class, ADI, CV²).

    ADI is ``n_usable / n_positive`` over usable days, so masked days never inflate it.
    CV² is the population variance of the positive quantities over their squared mean.
    A cut-off value itself falls on the upper side (ADI >= 1.32 is intermittent).
    """
    if n_usable == 0:
        return SeriesClass.UNCLASSIFIED, None, None
    if not positives:
        return SeriesClass.NO_DEMAND_OBSERVED, None, None
    n = len(positives)
    adi = Fraction(n_usable, n)
    xs = [to_fraction(p) for p in positives]
    mean = sum(xs, Fraction(0)) / n
    variance = sum((x * x for x in xs), Fraction(0)) / n - mean * mean
    cv2 = variance / (mean * mean)
    high_adi = adi >= to_fraction(config.adi_cutoff)
    high_cv2 = cv2 >= to_fraction(config.cv2_cutoff)
    if not high_adi:
        series_class = SeriesClass.ERRATIC if high_cv2 else SeriesClass.SMOOTH
    else:
        series_class = SeriesClass.LUMPY if high_cv2 else SeriesClass.INTERMITTENT
    return series_class, adi, cv2


def _median(values: Sequence[int]) -> Fraction | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return Fraction(ordered[mid])
    return Fraction(ordered[mid - 1] + ordered[mid], 2)


def profile_series(series: TrainingSeries, config: ForecastConfig) -> SeriesProfile:
    days = series.days
    usable = [d for d in days if d.state.usable]
    positive = [d for d in days if d.state is DayState.USABLE_POSITIVE]
    n_censored = sum(1 for d in days if d.state is DayState.MASKED_CENSORED)
    n_missing = sum(1 for d in days if d.state is DayState.MASKED_MISSING)
    n_pre = sum(1 for d in days if d.state is DayState.MASKED_PRE_EXPOSURE)
    known = [d for d in days if d.state.known]
    first_known = known[0].date if known else None
    span = (series.origin - first_known).days + 1 if first_known is not None else 0

    recent = days[-config.recent_days :]
    recent_usable = sum(1 for d in recent if d.state.usable)
    recent_known = sum(1 for d in recent if d.state.known)
    recent_masked = sum(1 for d in recent if not d.state.usable)

    values = [d.value for d in positive if d.value is not None]
    series_class, adi, cv2 = classify(len(usable), values, config)

    zeros = [d for d in usable if d.state is DayState.USABLE_ZERO]
    zero_share = Fraction(sum(1 for d in zeros if d.from_coverage), len(zeros)) if zeros else None
    no_evidence = (
        Fraction(
            sum(1 for d in usable if d.censoring is Censoring.NO_INVENTORY_EVIDENCE), len(usable)
        )
        if usable
        else None
    )
    last_positive = positive[-1].date if positive else None
    since = None if last_positive is None else (series.origin - last_positive).days
    intervals = [(b.date - a.date).days for a, b in itertools.pairwise(positive)]
    median_interval = _median(intervals)

    flags: set[str] = set()
    if n_censored > 0:
        flags.add("censored_days_excluded")
    if no_evidence is not None and no_evidence >= config.stockouts_undetectable_share:
        flags.add("stockouts_undetectable")
    if recent_usable > 0 and recent_masked > 0:
        flags.add("recent_gap")
    if series.exposure.days_masked > 0:
        flags.update({"leading_days_masked", "exposure_unestablished"})
        if series.exposure.basis is ExposureBasis.WINDOW_ONLY:
            flags.add("exposure_window_only")
    if 0 < len(usable) < config.short_history_days:
        flags.add("short_history")
    if 0 < len(positive) < config.few_demand_events:
        flags.add("few_demand_events")
    if series_class in (SeriesClass.INTERMITTENT, SeriesClass.LUMPY):
        flags.add("intermittent_demand")
    if since is not None:
        base = Fraction(config.discontinued_min_days)
        if median_interval is not None:
            base = max(base, config.discontinued_interval_multiple * median_interval)
        if since > base:
            flags.add("possibly_discontinued")

    return SeriesProfile(
        origin=series.origin,
        window_start=series.window_start,
        window_days=len(days),
        n_usable=len(usable),
        n_positive=len(positive),
        n_zero=len(zeros),
        n_missing=n_missing,
        n_censored=n_censored,
        n_pre_exposure=n_pre,
        n_known=len(known),
        span=span,
        first_known=first_known,
        last_usable=usable[-1].date if usable else None,
        last_positive=last_positive,
        recent_days=len(recent),
        recent_known=recent_known,
        recent_usable=recent_usable,
        recent_masked=recent_masked,
        adi=adi,
        cv2=cv2,
        series_class=series_class,
        zero_from_coverage_share=zero_share,
        no_inventory_evidence_share=no_evidence,
        median_interval_days=median_interval,
        days_since_last_positive=since,
        exposure=series.exposure,
        flags=frozenset(flags),
    )
